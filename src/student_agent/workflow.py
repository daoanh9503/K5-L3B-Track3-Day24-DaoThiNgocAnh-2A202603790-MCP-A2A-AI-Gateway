"""Multi-agent workflow for Day 24: coordinator, specialist agents and a verifier.

Every fact comes from the MCP Evidence Gateway; the customer's message only decides which
specialists the coordinator asks (it is a claim, never evidence).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter

SCHEMA_VERSION = "day24-l3a-output-v2"


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace("T", " "))


# --------------------------------------------------------------------------------------
# Coordinator helpers: intent from the customer's words (only used for routing)
# --------------------------------------------------------------------------------------
PAYMENT_WORDS = re.compile(
    r"charged|charge|twice|double|amount|payment|paid more|price", re.IGNORECASE
)
DELIVERY_WORDS = re.compile(r"late|promised date|never received|arrived", re.IGNORECASE)
REFUND_WORDS = re.compile(r"refund", re.IGNORECASE)


def classify_claim(message: str) -> set[str]:
    intents: set[str] = set()
    if PAYMENT_WORDS.search(message):
        intents.add("payment")
    if DELIVERY_WORDS.search(message):
        intents.add("delivery")
    if REFUND_WORDS.search(message):
        intents.add("refund")
    return intents


class CaseContext:
    """Shared state of one case: trace helpers and the evidence each agent consumed."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.cid = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.received_refs: set[str] = set()  # every ref the gateway returned in this case

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str]) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code, evidence_refs=refs or None)

    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        evidence = await self.gateway.call(tool, case_id=self.cid, **args)
        ref = evidence["evidence_ref"]
        self.received_refs.add(ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence


# --------------------------------------------------------------------------------------
# Specialist agents: each one only calls the tools of its own domain
# --------------------------------------------------------------------------------------
async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    found = order["data"].get("found", True) is not False
    result: dict[str, Any] = {"order": order, "found": found, "items": None}
    if found:
        items = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
        result["items"] = items
        lines = items["data"].get("items", [])
        result["goods_total"] = _money(sum(i["price"] + i["freight_value"] for i in lines))
        result["freight_total"] = _money(sum(i["freight_value"] for i in lines))
        limits = [_ts(i.get("shipping_limit_date")) for i in lines if i.get("shipping_limit_date")]
        result["latest_shipping_limit"] = max(limits) if limits else None
        result["status"] = order["data"].get("order_status")
    refs = [order["evidence_ref"]] + ([result["items"]["evidence_ref"]] if found else [])
    ctx.handoff("order-agent", "ORDER_FOUND" if found else "ORDER_NOT_FOUND", refs)
    return result


async def payment_agent(ctx: CaseContext, order_id: str, goods_total: float) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    ev = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    payments = [p for p in ev["data"].get("payments", []) if p.get("status") == "captured"]
    captured = _money(sum(p["payment_value"] for p in payments))
    duplicate = None
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    for p in payments:
        key = (p.get("authorization_id"), _money(p["payment_value"]))
        if key in seen:
            duplicate = p
            break
        seen[key] = p
    if duplicate is not None:
        finding = "DUPLICATE_CAPTURE"
    elif captured > goods_total + 0.005:
        finding = "OVERCHARGE"
    elif len(payments) > 1 and abs(captured - goods_total) <= 0.01:
        finding = "VALID_SPLIT"
    elif abs(captured - goods_total) <= 0.01:
        finding = "PAYMENT_MATCHES_ORDER"
    else:
        finding = "UNDERCHARGE_OR_PARTIAL"
    ctx.handoff("payment-agent", finding, [ev["evidence_ref"]])
    return {"evidence": ev, "payments": payments, "captured": captured,
            "duplicate": duplicate, "finding": finding}


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    ev = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = ev["data"].get("refunds", []) or []
    failed = [r for r in refunds if r.get("status") == "failed"]
    pending = [r for r in refunds if r.get("status") == "pending"]
    finding = "REFUND_FAILED" if failed else "REFUND_PENDING" if pending else "NO_REFUND"
    ctx.handoff("refund-agent", finding, [ev["evidence_ref"]])
    return {"evidence": ev, "failed": failed, "pending": pending, "finding": finding}


async def shipment_agent(ctx: CaseContext, order_id: str, order_data: dict[str, Any],
                         latest_limit: datetime | None) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    ev = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    ship = ev["data"]
    result: dict[str, Any] = {"evidence": ev, "found": ship.get("found", True) is not False,
                              "conflicts": [], "late": None, "late_days": None,
                              "seller_late": None, "policy_ref": None}
    if not result["found"]:
        ctx.handoff("shipment-agent", "SHIPMENT_NOT_FOUND", [ev["evidence_ref"]])
        return result

    order_delivered = order_data.get("order_delivered_customer_date")
    ship_delivered = ship.get("delivered_at")
    delivered = ship_delivered
    if order_delivered and ship_delivered and order_delivered != ship_delivered:
        # Two sources disagree: ask the policy which one is authoritative.
        pol = await ctx.fetch("shipment-agent", "get_policy", topic="data_sources")
        result["policy_ref"] = pol["evidence_ref"]
        rule = str(pol["data"].get("delivery_date", "")).lower()
        selected = "shipment" if "shipment" in rule or "carrier" in rule else "order"
        delivered = ship_delivered if selected == "shipment" else order_delivered
        result["conflicts"].append({
            "field": "delivered_at",
            "sources": ["order", "shipment"],
            "selected_source": selected,
            "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"
            if selected == "shipment" else "ORDER_RECORD_AUTHORITATIVE",
        })
    delivered = delivered or order_delivered
    estimated = ship.get("estimated_delivery_date") or order_data.get(
        "order_estimated_delivery_date")
    if delivered and estimated:
        d_day, e_day = _ts(delivered).date(), _ts(estimated).date()
        result["late"] = d_day > e_day  # calendar days, not hours
        result["late_days"] = (d_day - e_day).days
    handed = _ts(ship.get("handed_to_carrier_at"))
    limit = latest_limit or _ts(ship.get("shipping_limit_date"))
    if handed and limit:
        result["seller_late"] = handed > limit  # date AND time
    result["shipment_id"] = ship.get("shipment_id")
    result["carrier_id"] = ship.get("carrier_id")
    if result["late"]:
        code = "DELIVERED_LATE"
    else:
        code = "DELIVERED_ON_TIME" if delivered else "NOT_DELIVERED"
    ctx.handoff("shipment-agent", code, [ev["evidence_ref"]])
    return result


async def policy_agent(ctx: CaseContext, topic: str, decision: str) -> dict[str, Any]:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    ev = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=decision, evidence_refs=[ev["evidence_ref"]])
    ctx.handoff("policy-agent", decision, [ev["evidence_ref"]])
    return ev


# --------------------------------------------------------------------------------------
# Output helpers
# --------------------------------------------------------------------------------------
def _empty_output(cid: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": "insufficient_evidence",
                       "case_status": "needs_investigation", "confidence": 0.3},
        "affected_entities": {"order_ids": [], "item_ids": [], "seller_ids": [],
                              "payment_references": [], "shipment_ids": []},
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": []},
        "evidence_refs": [],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 0.0,
                                 "refund_lines": []},
        "resolution_actions": [],
    }


def _dedupe(values: list[Any]) -> list[Any]:
    out: list[Any] = []
    for v in values:
        if v is not None and v not in out:
            out.append(v)
    return out


def verifier(ctx: CaseContext, out: dict[str, Any]) -> dict[str, Any]:
    """Cross-check the draft; downgrade instead of 'fixing' when an invariant fails."""
    problems: list[str] = []
    fin = out["financial_resolution"]
    lines_total = _money(sum(line["amount_brl"] for line in fin["refund_lines"]))
    if abs(lines_total - fin["recommended_refund_brl"]) > 0.005:
        problems.append("REFUND_TOTAL_MISMATCH")
    if any(ref not in ctx.received_refs for ref in out["evidence_refs"]):
        problems.append("FOREIGN_EVIDENCE_REF")
    if not out["evidence_refs"]:
        problems.append("NO_EVIDENCE")
    status = out["assessment"]["case_status"]
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if out["assessment"]["primary_issue"] == "insufficient_evidence" and (
        fin["recommended_refund_brl"] > 0 or out["assessment"]["confidence"] > 0.5
    ):
        problems.append("INSUFFICIENT_EVIDENCE_OVERCONFIDENT")
    if not 0 <= out["assessment"]["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")

    if problems:
        out["evidence_refs"] = [r for r in out["evidence_refs"] if r in ctx.received_refs]
        out["assessment"] = {"primary_issue": out["assessment"]["primary_issue"],
                             "case_status": "needs_investigation",
                             "confidence": min(out["assessment"]["confidence"], 0.4)}
        out["financial_resolution"]["recommended_refund_brl"] = 0.0
        out["financial_resolution"]["refund_lines"] = []
        out["resolution_actions"] = ["ESCALATE_TO_HUMAN_REVIEW"]
    decision = "PASS" if not problems else "DOWNGRADED_" + "_".join(problems)[:60]
    ctx.trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
                   decision_code=decision, evidence_refs=out["evidence_refs"] or None)
    return out


# --------------------------------------------------------------------------------------
# Coordinator
# --------------------------------------------------------------------------------------
async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    cid = ctx.cid
    out = _empty_output(cid)
    order_ids = case.get("referenced_order_ids") or []
    intents = classify_claim(case.get("customer_message", ""))

    if not order_ids:
        # Nothing to look up: no evidence can be gathered, so no conclusion is possible.
        trace.emit(case_id=cid, event_type="verification_completed", actor="verifier",
                   decision_code="NO_ORDER_REFERENCED")
        out["root_cause_analysis"]["ranked_causes"] = [{"cause_code": "NO_ORDER_REFERENCED",
                                                        "rank": 1}]
        out["resolution_actions"] = ["REQUEST_ORDER_DETAILS"]
        return out
    order_id = order_ids[0]

    # 1. Order/item agent ---------------------------------------------------------------
    order = await order_agent(ctx, order_id)
    refs: list[str] = [order["order"]["evidence_ref"]]
    if not order["found"]:
        # Evidence of absence: the order does not exist in the source systems.
        out["root_cause_analysis"]["ranked_causes"] = [{"cause_code": "ORDER_NOT_FOUND",
                                                        "rank": 1}]
        out["root_cause_analysis"]["responsible_parties"] = [{"party_type": "unknown",
                                                              "party_id": None}]
        out["evidence_refs"] = refs
        out["resolution_actions"] = ["REQUEST_ORDER_DETAILS"]
        return verifier(ctx, out)

    order_data = order["order"]["data"]
    items = order["items"]["data"].get("items", [])
    refs.append(order["items"]["evidence_ref"])
    ent = out["affected_entities"]
    ent["order_ids"] = [order_id]
    ent["item_ids"] = _dedupe([i.get("item_id") for i in items])
    ent["seller_ids"] = _dedupe([i.get("seller_id") for i in items])
    status = order["status"]

    issue: str | None = None
    case_status = "action_required"
    confidence = 0.9
    causes: list[str] = []
    parties: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    actions: list[str] = []

    # 2. Refund agent: canceled/unavailable orders or explicit refund questions ------------
    refund = None
    if status in {"canceled", "unavailable"} or "refund" in intents:
        refund = await refund_agent(ctx, order_id)

    # 3. Payment agent: always needed to know how much was captured ----------------------
    payment = await payment_agent(ctx, order_id, order.get("goods_total", 0.0))
    pay_refs = [payment["evidence"]["evidence_ref"]]

    if refund and refund["failed"]:
        r = refund["failed"][0]
        pol = await policy_agent(ctx, "refund_sla", "REISSUE_FAILED_REFUND")
        issue = "refund_failed"
        causes = ["REFUND_FAILED_" + str(r.get("failure_reason", "unknown")).upper()]
        parties = [{"party_type": "payment_provider", "party_id": None}]
        lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": _money(r["amount"]),
                  "entity_id": r["refund_id"]}]
        actions = ["REISSUE_REFUND"]
        ent["payment_references"] = _dedupe([r.get("payment_reference")])
        refs += [refund["evidence"]["evidence_ref"], pol["evidence_ref"]]
    elif refund and refund["pending"]:
        r = refund["pending"][0]
        pol = await policy_agent(ctx, "refund_sla", "REFUND_PENDING_WITHIN_SLA")
        issue = "refund_pending"
        case_status = "no_action"
        causes = ["REFUND_IN_PROGRESS"]
        parties = [{"party_type": "platform", "party_id": None}]
        actions = ["INFORM_CUSTOMER_REFUND_ETA"]
        ent["payment_references"] = _dedupe([r.get("payment_reference")])
        refs += [refund["evidence"]["evidence_ref"], pol["evidence_ref"]]
    elif status in {"canceled", "unavailable"} and payment["captured"] > 0:
        decision = "REFUND_CANCELED_ORDER" if status == "canceled" else "REFUND_UNAVAILABLE"
        pol = await policy_agent(ctx, "refund", decision)
        issue = "canceled_order_paid" if status == "canceled" else "unavailable_order_paid"
        causes = ["ORDER_CANCELED_AFTER_CAPTURE" if status == "canceled"
                  else "ITEM_UNAVAILABLE_AFTER_CAPTURE"]
        parties = ([{"party_type": "platform", "party_id": None}] if status == "canceled"
                   else [{"party_type": "seller", "party_id": ent["seller_ids"][0]
                          if ent["seller_ids"] else None}])
        lines = [{"reason_code": "FULL_REFUND_CAPTURED_AMOUNT",
                  "amount_brl": payment["captured"], "entity_id": order_id}]
        actions = ["REFUND_FULL_CAPTURED_AMOUNT"]
        ent["payment_references"] = _dedupe([p["payment_reference"] for p in payment["payments"]])
        refs += pay_refs + [pol["evidence_ref"]]
        if refund:
            refs.append(refund["evidence"]["evidence_ref"])
    elif payment["finding"] == "DUPLICATE_CAPTURE":
        dup = payment["duplicate"]
        pol = await policy_agent(ctx, "payments", "REFUND_DUPLICATE_CAPTURE")
        issue = "duplicate_charge"
        causes = ["DUPLICATE_CAPTURE"]
        parties = [{"party_type": "payment_provider", "party_id": None}]
        lines = [{"reason_code": "DUPLICATE_CAPTURE", "amount_brl": _money(dup["payment_value"]),
                  "entity_id": dup["payment_reference"]}]
        actions = ["REFUND_DUPLICATE_CAPTURE"]
        ent["payment_references"] = _dedupe([p["payment_reference"] for p in payment["payments"]])
        refs += pay_refs + [pol["evidence_ref"]]
    elif payment["finding"] == "OVERCHARGE":
        diff = _money(payment["captured"] - order["goods_total"])
        pol = await policy_agent(ctx, "payments", "REFUND_OVERCHARGE")
        issue = "payment_mismatch"
        causes = ["CAPTURED_ABOVE_ORDER_TOTAL"]
        parties = [{"party_type": "platform", "party_id": None}]
        lines = [{"reason_code": "OVERCHARGE_DIFFERENCE", "amount_brl": diff,
                  "entity_id": order_id}]
        actions = ["REFUND_OVERCHARGE_DIFFERENCE"]
        ent["payment_references"] = _dedupe([p["payment_reference"] for p in payment["payments"]])
        refs += pay_refs + [pol["evidence_ref"]]
    elif payment["finding"] == "VALID_SPLIT" and "payment" in intents:
        pol = await policy_agent(ctx, "payments", "SPLIT_PAYMENT_VALID")
        issue = "valid_split_payment"
        case_status = "no_action"
        causes = ["VALID_SPLIT_PAYMENT"]
        parties = [{"party_type": "customer", "party_id": None}]
        actions = ["EXPLAIN_SPLIT_PAYMENT"]
        ent["payment_references"] = _dedupe([p["payment_reference"] for p in payment["payments"]])
        refs += pay_refs + [pol["evidence_ref"]]
    else:
        # 4. Shipment agent: delivery claims (late / never received) ----------------------
        ship = await shipment_agent(ctx, order_id, order_data, order.get("latest_shipping_limit"))
        out["data_conflicts"] = ship["conflicts"]
        refs.append(ship["evidence"]["evidence_ref"])
        if ship["policy_ref"]:
            refs.append(ship["policy_ref"])
        if ship["found"]:
            ent["shipment_ids"] = _dedupe([ship.get("shipment_id")])
        if ship["late"]:
            seller_fault = bool(ship["seller_late"])
            decision = "LATE_SELLER_HANDOFF" if seller_fault else "LATE_CARRIER_TRANSIT"
            pol = await policy_agent(ctx, "late_delivery", decision)
            issue = "late_delivery_seller" if seller_fault else "late_delivery_logistics"
            causes = ["SELLER_HANDED_OVER_LATE" if seller_fault else "CARRIER_TRANSIT_DELAY"]
            parties = ([{"party_type": "seller", "party_id": ent["seller_ids"][0]
                         if ent["seller_ids"] else None}] if seller_fault
                       else [{"party_type": "logistics_provider",
                              "party_id": ship.get("carrier_id")}])
            lines = [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                      "amount_brl": order["freight_total"], "entity_id": order_id}]
            actions = ["REFUND_FREIGHT"]
            refs.append(pol["evidence_ref"])
        elif ship["found"] and ship["late"] is False:
            # Evidence exists and contradicts the customer's claim.
            topic = "late_delivery" if "delivery" in intents else "payments"
            pol = await policy_agent(ctx, topic, "CLAIM_CONTRADICTED_BY_EVIDENCE")
            issue = "unsupported_claim"
            case_status = "no_action"
            causes = ["DELIVERED_ON_TIME" if "delivery" in intents else "PAYMENT_MATCHES_ORDER"]
            parties = [{"party_type": "customer", "party_id": None}]
            actions = ["EXPLAIN_EVIDENCE_TO_CUSTOMER"]
            refs.append(pol["evidence_ref"])
            if "payment" in intents:
                refs += pay_refs
                ent["payment_references"] = _dedupe(
                    [p["payment_reference"] for p in payment["payments"]])
        else:
            issue = "insufficient_evidence"
            case_status = "needs_investigation"
            confidence = 0.3
            causes = ["DELIVERY_EVIDENCE_MISSING"]
            parties = [{"party_type": "unknown", "party_id": None}]
            actions = ["ESCALATE_TO_HUMAN_REVIEW"]

    refund_total = _money(sum(line["amount_brl"] for line in lines))
    if out["data_conflicts"] and confidence > 0.8:
        confidence = 0.8  # resolved by policy, but two sources disagreed
    out["assessment"] = {"primary_issue": issue, "case_status": case_status,
                         "confidence": confidence}
    out["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": c, "rank": n} for n, c in enumerate(causes, 1)],
        "responsible_parties": parties,
    }
    out["evidence_refs"] = _dedupe(refs)
    out["financial_resolution"] = {"currency": "BRL", "recommended_refund_brl": refund_total,
                                   "refund_lines": lines}
    out["resolution_actions"] = actions
    return verifier(ctx, out)
