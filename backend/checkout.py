"""Server-side pricing, immutable quote snapshots and manual UPI payment requests."""
from __future__ import annotations
import io, json, re
from urllib.parse import urlencode
from fastapi import Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from main import app, db, owner, customer, settings, P, Depends as _Depends, HTTPException as _HTTPException

class Rates(BaseModel):
    bw_paise: int = Field(default=200, ge=0, le=1000000)
    color_paise: int = Field(default=1000, ge=0, le=1000000)
    duplex_discount: int = Field(default=0, ge=0, le=100)
    minimum_paise: int = Field(default=0, ge=0, le=1000000)
    upi_id: str = Field(default="", max_length=100, pattern=r"^[a-zA-Z0-9._@-]*$")
    payee: str = Field(default="Piyare Mobile Telecom", min_length=1, max_length=100)
    paper_rates_paise: dict[str, int] = Field(default_factory=dict)
    bw_paper_rates_paise: dict[str, int] = Field(default_factory=dict)
    color_paper_rates_paise: dict[str, int] = Field(default_factory=dict)
    duplex_extra_paise: int = Field(default=0, ge=0, le=1000000)
    service_charge_paise: int = Field(default=0, ge=0, le=1000000)
    special_paper_paise: int = Field(default=0, ge=0, le=1000000)
    bulk_threshold_pages: int = Field(default=0, ge=0, le=1000000)
    bulk_discount_percent: int = Field(default=0, ge=0, le=100)
    coupon_percentages: dict[str, int] = Field(default_factory=dict)

    @field_validator("paper_rates_paise")
    @classmethod
    def valid_paper_rates(cls, value):
        allowed = {"A4", "A3", "A5", "Letter", "Legal"}
        if set(value) - allowed or any(not isinstance(v, int) or v < 0 or v > 1000000 for v in value.values()):
            raise ValueError("Paper rates must use supported paper sizes and non-negative paise amounts")
        return value

    @field_validator("bw_paper_rates_paise", "color_paper_rates_paise")
    @classmethod
    def valid_colour_paper_rates(cls, value):
        allowed = {"A4", "A3", "A5", "Letter", "Legal"}
        if set(value) - allowed or any(not isinstance(v, int) or v < 0 or v > 1000000 for v in value.values()):
            raise ValueError("Paper rates must use supported sizes and non-negative paise amounts")
        return value

    @field_validator("coupon_percentages")
    @classmethod
    def valid_coupons(cls, value):
        if len(value) > 100 or any(not re.fullmatch(r"[A-Z0-9_-]{2,40}", k) or not isinstance(v, int) or not 1 <= v <= 90 for k, v in value.items()):
            raise ValueError("Coupon codes must be 2–40 uppercase letters/numbers and discount 1–90 percent")
        return value

def rates(c):
    row = c.execute("SELECT value FROM settings WHERE key='rates'").fetchone()
    if row:
        return Rates(**json.loads(row["value"]))
    config = settings(c)
    return Rates(bw_paise=round(float(config["bw"]) * 100),
                 color_paise=round(float(config["color"]) * 100),
                 payee=config["shop"])

@app.get(P + "/owner/rates", dependencies=[Depends(owner)])
def get_rates():
    with db() as c:
        return rates(c)

@app.put(P + "/owner/rates", dependencies=[Depends(owner)])
def save_rates(body: Rates):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('rates',?)",
                  (body.model_dump_json(),))
    return body

def calculate(c, order):
    config = rates(c)
    paper = getattr(order, "paper_size", "A4")
    per_sheet = max(1, int(getattr(order, "pages_per_sheet", 1)))
    pages, copies = int(order.pages), int(order.copies)
    if pages < 1 or copies < 1:
        raise HTTPException(422, "Pages and copies must be positive")
    base_rate = config.color_paise if order.color else config.bw_paise
    colour_rates = config.color_paper_rates_paise if order.color else config.bw_paper_rates_paise
    rate = colour_rates.get(paper, config.paper_rates_paise.get(paper, base_rate))
    printed_pages = pages * copies
    sides_per_sheet = per_sheet * (2 if order.duplex else 1)
    physical_sheets = ((pages + sides_per_sheet - 1) // sides_per_sheet) * copies
    subtotal = rate * printed_pages
    duplex_discount = round(subtotal * config.duplex_discount / 100) if order.duplex else 0
    duplex_extra = config.duplex_extra_paise * physical_sheets if order.duplex else 0
    bulk_discount = round(subtotal * config.bulk_discount_percent / 100) if (
        config.bulk_threshold_pages and printed_pages >= config.bulk_threshold_pages) else 0
    coupon = str(getattr(order, "coupon_code", "") or "").strip().upper()
    coupon_percent = config.coupon_percentages.get(coupon, 0) if coupon else 0
    if coupon and not coupon_percent:
        raise HTTPException(422, "Invalid or inactive coupon")
    coupon_discount = round(max(0, subtotal - duplex_discount - bulk_discount) * coupon_percent / 100)
    special = config.special_paper_paise * physical_sheets if getattr(order, "special_paper", False) else 0
    before_minimum = max(0, subtotal - duplex_discount - bulk_discount - coupon_discount
                         + duplex_extra + special + config.service_charge_paise)
    total = max(config.minimum_paise, before_minimum)
    return {
        "rate_paise": rate, "rate": rate / 100, "pages": pages, "copies": copies,
        "paper_size": paper, "pages_per_sheet": per_sheet, "physical_sheets": physical_sheets, "billable_pages": printed_pages,
        "subtotal_paise": subtotal, "duplex_discount_paise": duplex_discount,
        "bulk_discount_paise": bulk_discount, "coupon_discount_paise": coupon_discount,
        "duplex_extra_paise": duplex_extra, "special_paper_paise": special,
        "service_charge_paise": config.service_charge_paise,
        "minimum_paise": config.minimum_paise, "minimum_applied": total > before_minimum,
        "coupon_code": coupon, "coupon_percent": coupon_percent,
        "total_paise": total, "total": total / 100
    }

@app.get(P + "/orders/{oid}/upi")
def upi(oid: str, sid=Depends(customer)):
    with db() as c:
        row = c.execute("SELECT price FROM orders WHERE id=? AND session=?", (oid, sid)).fetchone()
        if not row:
            raise HTTPException(404, "Order not found")
        config = rates(c)
        if not config.upi_id:
            raise HTTPException(409, "UPI is not configured by the shop owner")
        price = json.loads(row["price"])
        total = int(price.get("total_paise", round(price["total"] * 100)))
        paid = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",
                         (oid,)).fetchone()[0]
        refunded = c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM refunds WHERE order_id=? AND status='recorded'",
                             (oid,)).fetchone()[0]
        amount = total - paid + refunded
        if amount <= 0:
            raise HTTPException(409, "No outstanding balance")
    uri = "upi://" + "pay?" + urlencode({
        "pa": config.upi_id, "pn": config.payee, "am": f"{amount/100:.2f}",
        "cu": "INR", "tn": "PMT-PRINT " + oid
    })
    return {"uri": uri, "amount_paise": amount, "verification": "Manual owner/staff confirmation required"}

@app.get(P + "/orders/{oid}/upi-qr")
def qr(oid: str, sid=Depends(customer)):
    from main import uid
    data = upi(oid, sid)
    import qrcode
    image = qrcode.make(data["uri"])
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return Response(stream.getvalue(), media_type="image/png",
                    headers={"Cache-Control": "no-store, private"})
