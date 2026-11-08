"""the data model (SPEC section 5). SQLite by default, PostgreSQL-ready (no SQLite-only types)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
                        create_engine, event)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def now():
    """naive UTC (stored as such in both databases)"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


ROLES = ("customer", "operator", "admin")
ORDER_STATES = ("received", "checked", "queued", "packed", "printing", "cooling", "post_processing", "qm", "ready",
                "shipped")
END_STATES = ("rejected", "cancelled")
STATE_LABELS = {"received": "Received", "checked": "Checked", "queued": "Accepted · waiting for print",
                "packed": "Planned for printing", "printing": "Printing", "cooling": "Cooling / unpacking",
                "post_processing": "Post-processing", "qm": "Quality check", "ready": "Ready for pickup",
                "shipped": "Picked up", "rejected": "Rejected", "cancelled": "Cancelled"}
# a print job (table builds): made by an operator from the waiting parts after packing them in netfabb (v0.3)
BUILD_STATES = ("planned", "printing", "cooling", "post_processing", "qm", "done")
BUILD_END = ("cancelled",)
BUILD_LABELS = {"planned": "Planned", "printing": "Printing", "cooling": "Cooling / unpacking",
                "post_processing": "Post-processing", "qm": "Quality check", "done": "Done", "cancelled": "Cancelled"}
# the order state a copy has while its print job is in this state
BUILD_TO_ORDER = {"planned": "packed", "printing": "printing", "cooling": "cooling",
                  "post_processing": "post_processing", "qm": "qm", "done": "qm"}
# v0.2 build states of the automatic packing, mapped when an old database is opened
OLD_BUILD_STATES = {"packing": "cancelled", "failed": "cancelled", "review": "planned", "released": "planned"}
PAYMENT_LABELS = {"pending": "Payment pending", "paid": "Paid (TWINT)", "approved": "Approved (Kostenstelle)",
                  "awaiting_approval": "Waiting for approval", "rejected": "Approval rejected", "failed": "Payment failed",
                  "not_required": "No payment"}


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="customer")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    tutorial_done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    membership: Mapped["Membership | None"] = relationship(back_populates="user", uselist=False)
    projects: Mapped[list["ProjectAccess"]] = relationship(back_populates="user", foreign_keys="ProjectAccess.user_id")

    @property
    def groups(self):
        """the main group (membership) and the additional project groups (v0.6)"""
        gs = [self.membership.group] if self.membership else []
        return gs + [p.group for p in self.projects if p.group not in gs]

    @property
    def primary_group(self):
        """the group an order is for unless another is chosen: the main group, else the first project group"""
        return self.group or (self.groups[0] if self.groups else None)

    def admin_of(self, group):
        """a group admin of this group (only the main group can make one an admin)"""
        return bool(group is not None and self.membership and self.membership.group_id == group.id
                    and self.membership.is_group_admin)

    @property
    def staff(self):
        return self.role in ("operator", "admin")

    @property
    def group(self):
        return self.membership.group if self.membership else None

    @property
    def is_group_admin(self):
        return bool(self.membership and self.membership.is_group_admin)


class Group(Base):
    __tablename__ = "groups"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="startup")          # startup | eth
    cost_center: Mapped[str | None] = mapped_column(String(40), unique=True, nullable=True)
    payment_method: Mapped[str] = mapped_column(String(20), default="twint")  # kostenstelle | twint
    approval_required: Mapped[bool] = mapped_column(Boolean, default=True)
    billing_name: Mapped[str] = mapped_column(String(200), default="")
    billing_email: Mapped[str] = mapped_column(String(254), default="")
    billing_address: Mapped[str] = mapped_column(Text, default="")
    invite_code: Mapped[str] = mapped_column(String(40), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    members: Mapped[list["Membership"]] = relationship(back_populates="group")


class Membership(Base):
    __tablename__ = "memberships"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), unique=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), index=True)
    is_group_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    user: Mapped[User] = relationship(back_populates="membership")
    group: Mapped[Group] = relationship(back_populates="members")


class ProjectAccess(Base):
    """an additional project group of a customer (v0.6), next to the main group of `memberships`: they order on it,
    it pays (its Kostenstelle) and its group admins approve - given by an operator accepting a GroupRequest"""
    __tablename__ = "project_access"
    __table_args__ = (UniqueConstraint("user_id", "group_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("groups.id"), index=True)
    by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    user: Mapped[User] = relationship(back_populates="projects", foreign_keys=[user_id])
    group: Mapped[Group] = relationship()


class GroupRequest(Base):
    """a customer asks for an (additional) project group (v0.6); an operator accepts or denies it with one click.
    group_id: the existing group it matches (by Kostenstelle or name) - else accepting makes a new group"""
    __tablename__ = "group_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    cost_center: Mapped[str] = mapped_column(String(40), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)   # pending | accepted | denied
    result_group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"), nullable=True)
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    user: Mapped[User] = relationship(foreign_keys=[user_id])
    group: Mapped["Group | None"] = relationship(foreign_keys=[group_id])
    result_group: Mapped["Group | None"] = relationship(foreign_keys=[result_group_id])
    decider: Mapped["User | None"] = relationship(foreign_keys=[decided_by])


class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    user: Mapped[User] = relationship()


class Token(Base):
    __tablename__ = "tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))                              # verify | reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class EmailCode(Base):
    """a one-time login code and link sent to an address (v0.5): login without a password, a guest's checkout"""
    __tablename__ = "email_codes"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    purpose: Mapped[str] = mapped_column(String(20), default="login")           # login | checkout
    code_hash: Mapped[str] = mapped_column(String(64))
    link_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")                # a new customer's name
    next: Mapped[str] = mapped_column(String(300), default="")
    invite: Mapped[str] = mapped_column(String(40), default="")              # a group's invite code (sign-up link)
    tries: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    ip: Mapped[str] = mapped_column(String(64), default="")


class FunnelCount(Base):
    """how many customers reach each step of ordering, per day (v0.5: Admin > Funnel)"""
    __tablename__ = "funnel_counts"
    __table_args__ = (UniqueConstraint("day", "step"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[str] = mapped_column(String(10), index=True)                    # YYYY-MM-DD (local)
    step: Mapped[str] = mapped_column(String(20))
    n: Mapped[int] = mapped_column(Integer, default=0)


class Upload(Base):
    __tablename__ = "uploads"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    original_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(80))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="pending")         # pending | analysing | ready | failed
    error: Mapped[str] = mapped_column(Text, default="")
    parts: Mapped[list] = mapped_column(JSON, default=list)                     # per part: analysis + suggestions
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    purpose: Mapped[str] = mapped_column(String(10), default="order")        # order | check (Design check, v0.3)
    guest_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # a guest's (v0.5, hashed)
    prefill: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # "Order again": the settings per part (v0.5)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="received", index=True)
    payment_method: Mapped[str] = mapped_column(String(20))
    payment_status: Mapped[str] = mapped_column(String(20), default="pending")
    cost_center: Mapped[str | None] = mapped_column(String(40), nullable=True)
    due_date: Mapped[datetime] = mapped_column(DateTime)
    desired_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    totals: Mapped[dict] = mapped_column(JSON, default=dict)
    currency: Mapped[str] = mapped_column(String(3), default="CHF")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    placed_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_reason: Mapped[str] = mapped_column(Text, default="")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    check_notes: Mapped[str] = mapped_column(Text, default="")
    report_path: Mapped[str] = mapped_column(String(500), default="")
    report_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    accounting_exported_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    next_step: Mapped[str] = mapped_column(Text, default="")             # handover note for the next operator
    cost_center_name: Mapped[str] = mapped_column(String(200), default="")
    user: Mapped[User] = relationship(foreign_keys=[user_id])
    assignee: Mapped["User | None"] = relationship(foreign_keys=[assignee_id])
    group: Mapped[Group | None] = relationship()
    approver: Mapped[User | None] = relationship(foreign_keys=[approved_by])
    messages: Mapped[list["Message"]] = relationship(back_populates="order", order_by="Message.id")
    items: Mapped[list["OrderItem"]] = relationship(back_populates="order", order_by="OrderItem.id")
    payments: Mapped[list["Payment"]] = relationship(back_populates="order", order_by="Payment.id")

    @property
    def total_gross(self):
        return float((self.totals or {}).get("gross", 0.0))


class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("uploads.id"))
    part_index: Mapped[int] = mapped_column(Integer, default=0)
    pos: Mapped[int] = mapped_column(Integer, default=1)                        # 1, 2, ... within the order
    name: Mapped[str] = mapped_column(String(200))
    material: Mapped[str] = mapped_column(String(10))
    finishes: Mapped[list] = mapped_column(JSON, default=list)
    qty: Mapped[int] = mapped_column(Integer)
    goal: Mapped[str] = mapped_column(String(20), default="balanced")
    holes_critical: Mapped[bool] = mapped_column(Boolean, default=False)
    grouped: Mapped[bool] = mapped_column(Boolean, default=False)
    volume_cm3: Mapped[float] = mapped_column(Float, default=0.0)
    unit_price: Mapped[float] = mapped_column(Float, default=0.0)
    line_total: Mapped[float] = mapped_column(Float, default=0.0)
    analysis: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="received")
    qm_status: Mapped[str] = mapped_column(String(10), default="open")         # open | pass | fail
    qm_notes: Mapped[str] = mapped_column(Text, default="")
    critical_dims: Mapped[list] = mapped_column(JSON, default=list)          # the customer's: [{text, nominal, tol}]
    orientation: Mapped[dict] = mapped_column(JSON, default=dict)           # locked by the customer: {R, locked}
    steps: Mapped[dict] = mapped_column(JSON, default=dict)                 # steps done: {key: {by, by_id, at}}
    order: Mapped[Order] = relationship(back_populates="items")
    upload: Mapped[Upload] = relationship()
    copies: Mapped[list["BuildCopy"]] = relationship(back_populates="item", order_by="BuildCopy.copy_no")
    plan: Mapped[list["Measurement"]] = relationship(back_populates="item", order_by="Measurement.id")

    @property
    def part_id(self):
        """the id every copy of this item carries through packing, printing and QM"""
        return f"{self.order.number.replace('-', '')}-{self.pos}"


class Payment(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    provider_ref: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    amount_rappen: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="CHF")
    status: Mapped[str] = mapped_column(String(20), default="created")        # created | pending | paid | failed | cancelled
    redirect_url: Mapped[str] = mapped_column(String(1000), default="")
    raw: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    order: Mapped[Order] = relationship(back_populates="payments")


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(20))
    event_id: Mapped[str] = mapped_column(String(200), unique=True)
    payment_id: Mapped[int | None] = mapped_column(ForeignKey("payments.id"), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Build(Base):
    """a print job: copies of order items printed together in one build unit"""
    __tablename__ = "builds"
    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(30), unique=True)
    material: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(20), default="planned", index=True)
    reason: Mapped[str] = mapped_column(String(20), default="manual")           # manual | overflow
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[dict] = mapped_column(JSON, default=dict)
    height_mm: Mapped[float] = mapped_column(Float, default=0.0)
    density: Mapped[float] = mapped_column(Float, default=0.0)
    n_copies: Mapped[int] = mapped_column(Integer, default=0)
    dir: Mapped[str] = mapped_column(String(500), default="")
    files: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    edit_moves: Mapped[list] = mapped_column(JSON, default=list)
    printer: Mapped[str] = mapped_column(String(100), default="HP Jet Fusion 5600")
    build_unit: Mapped[str] = mapped_column(String(50), default="")
    planned_start: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)    # set by the operator
    operator_notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    packed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    printing_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cooling_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    post_processing_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    qm_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    stamps: Mapped[dict] = mapped_column(JSON, default=dict)                   # per state: {by, by_id, at} (v0.3)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    copies: Mapped[list["BuildCopy"]] = relationship(back_populates="build", order_by="BuildCopy.id")
    creator: Mapped["User | None"] = relationship(foreign_keys=[created_by])

    @property
    def live(self):
        return self.status not in BUILD_END

    @property
    def placed_copies(self):
        return [c for c in self.copies if c.placed]

    @property
    def volume_cm3(self):
        return sum(c.item.volume_cm3 for c in self.copies if c.placed)

    @property
    def order_ids(self):
        return sorted({c.item.order_id for c in self.copies if c.placed})


class BuildCopy(Base):
    __tablename__ = "build_copies"
    id: Mapped[int] = mapped_column(primary_key=True)
    build_id: Mapped[int] = mapped_column(ForeignKey("builds.id"), index=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"), index=True)
    copy_no: Mapped[int] = mapped_column(Integer)
    knapsack_name: Mapped[str] = mapped_column(String(300), default="")
    placed: Mapped[bool] = mapped_column(Boolean, default=False)
    pose: Mapped[dict] = mapped_column(JSON, default=dict)                     # R, t, lo, hi, euler, nested_in, up
    qm_status: Mapped[str] = mapped_column(String(10), default="open")
    build: Mapped[Build] = relationship(back_populates="copies")
    item: Mapped[OrderItem] = relationship(back_populates="copies")


class QMRecord(Base):
    __tablename__ = "qm_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    build_id: Mapped[int | None] = mapped_column(ForeignKey("builds.id"), nullable=True, index=True)
    order_item_id: Mapped[int | None] = mapped_column(ForeignKey("order_items.id"), nullable=True, index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[str] = mapped_column(String(20))                              # note | measurement | photo
    text: Mapped[str] = mapped_column(Text, default="")
    nominal: Mapped[float | None] = mapped_column(Float, nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    tol: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str] = mapped_column(String(10), default="mm")
    file_path: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    author: Mapped[User] = relationship()

    @property
    def in_tolerance(self):
        if self.kind != "measurement" or self.value is None or self.nominal is None or self.tol is None:
            return None
        return abs(self.value - self.nominal) <= self.tol + 1e-9


class Measurement(Base):
    """the QM measurement plan of an order item: the customer's critical dimensions and dimensions the portal picks
    at random from the part's geometry; the operator types the measured values (SPEC 12)"""
    __tablename__ = "measurements"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("order_items.id"), index=True)
    source: Mapped[str] = mapped_column(String(10))                            # customer | random
    feature: Mapped[str] = mapped_column(String(300))
    how: Mapped[str] = mapped_column(String(300), default="")                  # what to measure, with which tool
    nominal: Mapped[float] = mapped_column(Float)
    tol: Mapped[float] = mapped_column(Float)
    copy_no: Mapped[int] = mapped_column(Integer, default=1)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    measured_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    measured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    item: Mapped[OrderItem] = relationship(back_populates="plan")
    measurer: Mapped["User | None"] = relationship()

    @property
    def ok(self):
        if self.value is None:
            return None
        return abs(self.value - self.nominal) <= self.tol + 1e-9


class Message(Base):
    """the chat of an order between the customer and the operators; internal=True: staff only (handover notes)"""
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    internal: Mapped[bool] = mapped_column(Boolean, default=False)
    kind: Mapped[str] = mapped_column(String(20), default="message")         # message | note | status (system)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    read_by_customer: Mapped[bool] = mapped_column(Boolean, default=False)
    read_by_staff: Mapped[bool] = mapped_column(Boolean, default=False)
    order: Mapped[Order] = relationship(back_populates="messages")
    author: Mapped["User | None"] = relationship()


class CostCenter(Base):
    """the ETH Kostenstellen known to the print service (imported from ETH's list: CSV upload or SQL sync)"""
    __tablename__ = "cost_centers"
    number: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(40), default="", index=True)    # without separators (lookup)
    name: Mapped[str] = mapped_column(String(300), default="")
    unit: Mapped[str] = mapped_column(String(200), default="")
    owner_name: Mapped[str] = mapped_column(String(200), default="")
    owner_email: Mapped[str] = mapped_column(String(254), default="")
    valid_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str] = mapped_column(String(40), default="csv")
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Popup(Base):
    __tablename__ = "popups"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    starts_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    ends_at: Mapped[datetime] = mapped_column(DateTime)
    target: Mapped[str] = mapped_column(String(10), default="all")             # all | groups
    group_ids: Mapped[list] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PopupSeen(Base):
    __tablename__ = "popup_seen"
    __table_args__ = (UniqueConstraint("popup_id", "user_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    popup_id: Mapped[int] = mapped_column(ForeignKey("popups.id"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    ref: Mapped[str] = mapped_column(String(50), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    run_after: Mapped[datetime] = mapped_column(DateTime, default=now)
    locked_by: Mapped[str] = mapped_column(String(100), default="")
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60), index=True)
    target: Mapped[str] = mapped_column(String(60), default="", index=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    user: Mapped[User | None] = relationship()


def make_engine(url):
    kw = {}
    if url.startswith("sqlite"):
        kw["connect_args"] = {"check_same_thread": False, "timeout": 30}
    eng = create_engine(url, future=True, **kw)
    if url.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _pragmas(con, _rec):
            cur = con.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()
    return eng


def make_sessionmaker(engine):
    return sessionmaker(engine, expire_on_commit=False, future=True)
