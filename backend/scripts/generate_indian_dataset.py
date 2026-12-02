"""Deterministic INR retail fixtures. Times are relative to one aware UTC instant."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

POLICY = json.loads((Path(__file__).resolve().parents[1] / "app/support_policy.json").read_text())
# Each family has four models. Names, purchase currency and box contents are explicit.
FAMILIES = [
    (
        "EL",
        "electronics",
        "phone",
        ["ProPhone X14", "ProPhone X14 Lite", "BudgetPhone A5", "PixelPro 9"],
        [74999, 42999, 12999, 62999],
        ["USB-C cable", "SIM tool"],
    ),
    (
        "EL",
        "electronics",
        "laptop",
        ["UltraBook Pro 15", "UltraBook Air 13", "GamerBook X17", "WorkBook 14"],
        [89999, 64999, 124999, 47999],
        ["Power adapter"],
    ),
    (
        "EL",
        "electronics",
        "tablet",
        ["ProTab 12", "StudyTab 10", "SketchTab 11", "MiniTab 8"],
        [39999, 18999, 32999, 12999],
        ["USB-C cable"],
    ),
    (
        "EL",
        "electronics",
        "smart device",
        ["SmartHub 3.0", "SmartCam Pro", "MeshRouter AX", "SmartThermo E2"],
        [9999, 5999, 7499, 14999],
        ["Power adapter"],
    ),
    (
        "AP",
        "appliances",
        "air purifier",
        ["AirPure 360", "AirPure Compact", "AirPure Max", "AirPure Quiet"],
        [18999, 8999, 25999, 15999],
        ["Filter cartridge"],
    ),
    (
        "AP",
        "appliances",
        "robot vacuum",
        ["RoboClean X1", "RoboClean Mini", "RoboClean Mop", "RoboClean Plus"],
        [34999, 18999, 29999, 38999],
        ["Dock", "Side brush"],
    ),
    (
        "AP",
        "appliances",
        "cooker",
        ["SmartCooker Pro", "RiceChef Mini", "RiceChef Family", "SteamPot Duo"],
        [6999, 2499, 4499, 5999],
        ["Inner bowl", "Rice spoon"],
    ),
    (
        "AP",
        "appliances",
        "kettle",
        ["QuickBoil 1L", "QuickBoil 1.5L", "TeaKettle Glass", "TravelKettle Mini"],
        [1499, 1999, 2499, 999],
        ["Power base"],
    ),
    (
        "AW",
        "audio_wearables",
        "earbuds",
        ["BassBuds TWS", "BassBuds Pro ANC", "AirPodsport Lite", "PulseBuds Mini"],
        [3499, 7999, 2999, 1999],
        ["Charging case", "Ear tips"],
    ),
    (
        "AW",
        "audio_wearables",
        "headphones",
        ["SoundWave Pro Headphones", "SoundWave Lite", "StudioWave Wired", "BeatTrack Wireless"],
        [19999, 4499, 5499, 9999],
        ["Audio cable"],
    ),
    (
        "AW",
        "audio_wearables",
        "wearable",
        ["SmartWatch Series 5", "FitBand Ultra", "StepBand Lite", "ActiveWatch GPS"],
        [29999, 3499, 1999, 9999],
        ["Charging cable"],
    ),
    (
        "AW",
        "audio_wearables",
        "speaker",
        ["SoundBar X500", "SoundBar Mini", "RoomBeat Stereo", "PartyBeat Go"],
        [24999, 9999, 7499, 4499],
        ["Power cable"],
    ),
    (
        "AC",
        "accessories",
        "adapter",
        ["USB-C Hub Pro 7-in-1", "USB-C VGA Adapter", "USB-C Ethernet Hub", "HDMI Travel Hub"],
        [2999, 799, 1299, 1699],
        [],
    ),
    (
        "AC",
        "accessories",
        "stand",
        ["LaptopStand Ergo", "DeskStand Fold", "TabletStand Flex", "MonitorStand Wide"],
        [1999, 999, 799, 2499],
        [],
    ),
    (
        "AC",
        "accessories",
        "charger",
        ["Wireless Charger Pad", "Travel Charger 30W", "Desk Charger 65W", "Car Charger Duo"],
        [1299, 799, 1999, 649],
        [],
    ),
    (
        "AC",
        "accessories",
        "cable",
        ["FlexCable USB-C 1m", "FlexCable USB-C 2m", "ViewCable HDMI", "LinkCable USB-A"],
        [399, 599, 799, 299],
        [],
    ),
]

# Owner, fulfillment, elapsed minutes since purchase (active) or latest event, line SKUs.
DAY = 1440
SCENARIOS = [
    (1, "active", 20, "EL01"),
    (1, "active", 45, "AC01"),
    (1, "active", 61, "EL02"),
    (2, "active", 25, "AP01"),
    (2, "shipped", 360, "EL03"),
    (2, "shipped", 720, "AC02*2"),
    (3, "delivered", 720, "AW01 AC03"),
    (4, "delivered", DAY, "AP02 AC04"),
    (3, "delivered", 2160, "EL04 AC05"),
    (4, "delivered", 2820, "AW02"),
    (4, "delivered", 2940, "EL06"),
    (3, "delivered", 14 * DAY, "AW03"),
    (5, "delivered", 16 * DAY, "EL05"),
    (5, "delivered", 90 * DAY, "AP03"),
    (6, "delivered", 360, "EL07"),
    (6, "delivered", 1080, "AW04"),
    (7, "delivered", 480, "AW01"),
    (7, "delivered", 1200, "AW01 AC06"),
    (8, "delivered", 600, "EL08"),
    (8, "delivered", 29 * DAY, "AC07"),
    (4, "delivered", 30 * DAY + 60, "AC08"),
    (5, "delivered", 31 * DAY, "AC09"),
    (1, "cancelled", DAY, "EL09"),
    (2, "cancelled", 2 * DAY, "AC10"),
    (4, "refunded", 8 * DAY, "AW05"),
    (5, "refunded", 12 * DAY, "AP04"),
    (3, "delivered", 4 * DAY, "AC11*2 AW06"),
    (8, "delivered", 7 * DAY, "EL10 AC12"),
    (2, "active", 60, "AP05"),
    (6, "shipped", 180, "EL11"),
    (7, "delivered", 2 * DAY, "AW07"),
    (8, "delivered", 30 * DAY, "AC13"),
]


def catalog():
    products = []
    for prefix, category, family, names, prices, accessories in FAMILIES:
        months = POLICY["warranty_months"]["laptop" if family == "laptop" else category]
        for name, price in zip(names, prices, strict=True):
            index = len(products)
            products.append(
                dict(
                    id=index + 1,
                    sku=f"{prefix}{index%16+1:02}",
                    name=name,
                    price=price,
                    category=category,
                    stock=40 + index,
                    warranty_months=months,
                    in_box_accessories=accessories,
                    description=f"{name} ({family}). {months}-month manufacturer warranty.",
                )
            )
    return products


def generate_full_dataset(as_of=None):
    now = as_of or datetime.now(timezone.utc)
    if now.utcoffset() is None:
        raise ValueError("as_of requires a timezone")
    now = now.astimezone(timezone.utc)
    products = catalog()
    by_sku = {p["sku"]: p for p in products}
    names = ["Asha", "Dev", "Mira", "Kabir", "Isha", "Neel", "Tara", "Ravi"]
    customers = [
        dict(
            id=i, name=name, email=f"demo{i:02}@example.test", created_at=now - timedelta(days=365)
        )
        for i, name in enumerate(names, 1)
    ]
    orders, lines, payments, tickets = [], [], [], []
    for i, (owner, status, minutes, basket) in enumerate(SCENARIOS, 1):
        event = now - timedelta(minutes=minutes)
        delivered = event if status in {"delivered", "refunded"} else None
        shipped = (
            delivered - timedelta(days=2) if delivered else event if status == "shipped" else None
        )
        purchased = shipped - timedelta(days=1) if shipped else event
        processed = purchased + timedelta(minutes=90) if shipped else None
        if i == 4:
            processed = now - timedelta(minutes=5)
        total = 0
        for n, entry in enumerate(basket.split(), 1):
            sku, _, qty = entry.partition("*")
            product = by_sku[sku]
            qty = int(qty or 1)
            lines.append(
                dict(
                    id=len(lines) + 1,
                    order_id=i,
                    line_number=n,
                    product_id=product["id"],
                    quantity=qty,
                    unit_price_inr=product["price"],
                )
            )
            total += product["price"] * qty
        first = by_sku[basket.split()[0].partition("*")[0]]
        orders.append(
            dict(
                id=i,
                customer_id=owner,
                product_id=first["id"],
                order_date=purchased,
                status=status,
                tracking_number=f"DEMO-TRK-{i:03}" if shipped else None,
                shipping_address=dict(
                    line1=f"{owner} Demo Lane",
                    city="Pune",
                    state="Maharashtra",
                    postal_code="411001",
                    country="IN",
                ),
                processing_started_at=processed,
                shipped_at=shipped,
                delivered_at=delivered,
            )
        )
        payments.append(
            dict(
                id=i,
                customer_id=owner,
                order_id=i,
                transaction_reference=f"DEMO-D{i:02}",
                status="pending" if i == 19 else "refunded" if status == "refunded" else "captured",
                amount=total,
                currency="INR",
                payment_method=("UPI", "Card", "Net Banking", "Wallet")[(i - 1) % 4],
                processed_at=now if status == "refunded" else None if i == 19 else purchased,
                created_at=purchased,
            )
        )
    for index, (oid, status, subject, kind) in enumerate(
        [
            (5, "open", "Tracking a dispatched phone", "inquiry"),
            (7, "pending_customer", "Ear tips missing", "inquiry"),
            (13, "in_progress", "Laptop power adapter diagnosis", "technical_issue"),
            (16, "escalated", "Delivery investigation", "inquiry"),
            (19, "open", "Payment confirmation required", "billing"),
            (25, "closed", "Refund completed", "refund"),
        ],
        1,
    ):
        tickets.append(
            dict(
                id=index,
                customer_id=orders[oid - 1]["customer_id"],
                order_id=oid,
                order_index=oid - 1,
                subject=subject,
                description=subject,
                type=kind,
                status=status,
                priority="medium",
                channel="chat",
                created_at=now - timedelta(minutes=20),
                updated_at=now,
                closed_at=now if status == "closed" else None,
            )
        )
    for customer in customers:
        customer["total_orders"] = sum(o["customer_id"] == customer["id"] for o in orders)
        customer["open_tickets"] = sum(
            t["customer_id"] == customer["id"] and t["status"] != "closed" for t in tickets
        )
    return dict(
        customers=customers,
        products=products,
        orders=orders,
        order_items=lines,
        payment_records=payments,
        tickets=tickets,
    )
