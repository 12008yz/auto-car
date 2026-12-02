from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from billing.db import connect, init_db
from billing.skus import ACTION_COST, FREE_DAILY, Action, Rail, get_sku
import config as _config

_lock = threading.RLock()
_initialized = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _today() -> str:
    return _now().date().isoformat()


def _ensure_init() -> None:
    global _initialized
    if _initialized:
        return
    with _lock:
        if not _initialized:
            init_db()
            _initialized = True


def default_rail(language_code: str | None) -> Rail:
    code = (language_code or "").lower()
    if code.startswith("ru"):
        return "unitpay"
    return "stars"


@dataclass
class ConsumeResult:
    ok: bool
    reason: str = ""
    message: str = ""
    charged: str = ""  # "credits" | "daily" | ""
    amount: int = 0


@dataclass
class BalanceInfo:
    telegram_id: int
    rail: Rail
    tier: str
    expires_at: str | None
    credits: int
    daily_ask: int
    daily_summary: int
    daily_card: int
    daily_image: int
    daily_write: int
    daily_edit: int
    daily_ask_limit: int
    daily_summary_limit: int
    daily_card_limit: int
    daily_image_limit: int
    daily_write_limit: int
    daily_edit_limit: int
    is_pro: bool


def ensure_user(telegram_id: int, language_code: str | None = None) -> Rail:
    _ensure_init()
    rail = default_rail(language_code)
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT locale_rail FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        if row is None:
            now = _iso(_now())
            today = _today()
            conn.execute(
                "INSERT INTO users (telegram_id, locale_rail, created_at) VALUES (?, ?, ?)",
                (telegram_id, rail, now),
            )
            conn.execute(
                "INSERT INTO wallets (telegram_id, credits_balance, daily_ask, daily_summary, "
                "daily_card, daily_image, daily_write, daily_edit, daily_date) "
                "VALUES (?, 0, 0, 0, 0, 0, 0, 0, ?)",
                (telegram_id, today),
            )
            conn.execute(
                "INSERT INTO subscriptions (telegram_id, tier, expires_at, source, external_id) "
                "VALUES (?, 'free', NULL, NULL, NULL)",
                (telegram_id,),
            )
            conn.commit()
            return rail
        return row["locale_rail"]  # type: ignore[return-value]


def set_rail(telegram_id: int, rail: Rail, language_code: str | None = None) -> None:
    ensure_user(telegram_id, language_code)
    if rail not in {"unitpay", "stars"}:
        raise ValueError("rail must be unitpay or stars")
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE users SET locale_rail = ? WHERE telegram_id = ?",
            (rail, telegram_id),
        )
        conn.commit()


def get_rail(telegram_id: int, language_code: str | None = None) -> Rail:
    rail = ensure_user(telegram_id, language_code)
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT locale_rail FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        return (row["locale_rail"] if row else rail)  # type: ignore[return-value]


def _reset_daily_if_needed(conn, telegram_id: int) -> None:
    today = _today()
    row = conn.execute(
        "SELECT daily_date FROM wallets WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()
    if row is None:
        return
    if row["daily_date"] != today:
        conn.execute(
            "UPDATE wallets SET daily_ask = 0, daily_summary = 0, daily_card = 0, "
            "daily_image = 0, daily_write = 0, daily_edit = 0, daily_date = ? "
            "WHERE telegram_id = ?",
            (today, telegram_id),
        )


def _is_pro(conn, telegram_id: int) -> bool:
    row = conn.execute(
        "SELECT tier, expires_at FROM subscriptions WHERE telegram_id = ?",
        (telegram_id,),
    ).fetchone()
    if row is None:
        return False
    if row["tier"] != "pro":
        return False
    expires = _parse_iso(row["expires_at"])
    if expires is None:
        return False
    return expires > _now()


def get_balance(telegram_id: int, language_code: str | None = None) -> BalanceInfo:
    ensure_user(telegram_id, language_code)
    with _lock, connect() as conn:
        _reset_daily_if_needed(conn, telegram_id)
        conn.commit()
        user = conn.execute(
            "SELECT locale_rail FROM users WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        wallet = conn.execute(
            "SELECT credits_balance, daily_ask, daily_summary, daily_card, daily_image, "
            "daily_write, daily_edit FROM wallets WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        sub = conn.execute(
            "SELECT tier, expires_at FROM subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        is_pro = _is_pro(conn, telegram_id)
        return BalanceInfo(
            telegram_id=telegram_id,
            rail=user["locale_rail"],
            tier="pro" if is_pro else "free",
            expires_at=sub["expires_at"] if sub else None,
            credits=int(wallet["credits_balance"] if wallet else 0),
            daily_ask=int(wallet["daily_ask"] if wallet else 0),
            daily_summary=int(wallet["daily_summary"] if wallet else 0),
            daily_card=int(wallet["daily_card"] if wallet else 0),
            daily_image=int(wallet["daily_image"] if wallet else 0),
            daily_write=int(wallet["daily_write"] if wallet else 0),
            daily_edit=int(wallet["daily_edit"] if wallet else 0),
            daily_ask_limit=FREE_DAILY["ask"],
            daily_summary_limit=FREE_DAILY["ask"],  # общий бакет с ask
            daily_card_limit=FREE_DAILY["card"],
            daily_image_limit=FREE_DAILY["image"],
            daily_write_limit=FREE_DAILY["write"],
            daily_edit_limit=FREE_DAILY["edit"],
            is_pro=is_pro,
        )


def _daily_column(action: Action) -> str:
    # ask + summary → общий счётчик daily_ask
    if action in {"ask", "summary"}:
        return "daily_ask"
    return {
        "card": "daily_card",
        "image": "daily_image",
        "write": "daily_write",
        "edit": "daily_edit",
    }[action]


def _free_daily_limit(action: Action) -> int:
    if action in {"ask", "summary"}:
        return int(FREE_DAILY["ask"])
    return int(FREE_DAILY.get(action, 0))


def _credits_ru(n: int) -> str:
    """Russian plural: 1 кредит, 2–4 кредита, 5+ кредитов."""
    n = abs(int(n))
    mod10, mod100 = n % 10, n % 100
    if mod10 == 1 and mod100 != 11:
        word = "кредит"
    elif mod10 in {2, 3, 4} and mod100 not in {12, 13, 14}:
        word = "кредита"
    else:
        word = "кредитов"
    return f"{n} {word}"


# usage_daily column names (write is quoted — SQL reserved word)
_USAGE_COL: dict[Action, str] = {
    "ask": "ask",
    "summary": "summary",
    "card": "card",
    "image": "image",
    "write": '"write"',
    "edit": "edit",
}


def _record_usage_conn(
    conn: Any, telegram_id: int, action: Action, day: str | None = None
) -> None:
    col = _USAGE_COL[action]
    d = day or _today()
    conn.execute(
        f"INSERT INTO usage_daily (telegram_id, day, {col}) VALUES (?, ?, 1) "
        f"ON CONFLICT(telegram_id, day) DO UPDATE SET {col} = {col} + 1",
        (telegram_id, d),
    )


def record_usage(
    telegram_id: int, action: Action, day: str | None = None
) -> None:
    """Increment usage_daily for an action (tests / backfill)."""
    _ensure_init()
    with _lock, connect() as conn:
        _record_usage_conn(conn, telegram_id, action, day=day)
        conn.commit()


def consume(telegram_id: int, action: Action, language_code: str | None = None) -> ConsumeResult:
    ensure_user(telegram_id, language_code)
    if _config.BILLING_OPEN_ACCESS:
        # Лимиты не блокируют, но дневные счётчики ведём — чтобы в /balance
        # было видно использование и очистка чата их не «обнуляла» визуально.
        _bump_daily_counter(telegram_id, action)
        return ConsumeResult(ok=True, charged="open", amount=0)

    cost = ACTION_COST[action]
    with _lock, connect() as conn:
        _reset_daily_if_needed(conn, telegram_id)

        wallet = conn.execute(
            "SELECT credits_balance FROM wallets WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        balance = int(wallet["credits_balance"] if wallet else 0)

        # 1) Дневная бесплатная попытка (edit: limit 0)
        limit = _free_daily_limit(action)
        if limit > 0:
            col = _daily_column(action)
            daily = conn.execute(
                f"SELECT {col} AS used FROM wallets WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            used = int(daily["used"] if daily else 0)
            if used < limit:
                conn.execute(
                    f"UPDATE wallets SET {col} = {col} + 1 WHERE telegram_id = ?",
                    (telegram_id,),
                )
                _record_usage_conn(conn, telegram_id, action)
                conn.commit()
                return ConsumeResult(ok=True, charged="daily", amount=0)

        # 2) Кредиты
        if balance >= cost:
            conn.execute(
                "UPDATE wallets SET credits_balance = credits_balance - ? WHERE telegram_id = ?",
                (cost, telegram_id),
            )
            _record_usage_conn(conn, telegram_id, action)
            conn.commit()
            return ConsumeResult(ok=True, charged="credits", amount=cost)

        # 3) Отказ
        conn.commit()
        if action == "edit":
            return ConsumeResult(
                ok=False,
                reason="no_credits",
                message=(
                    f"Чтобы править Word, нужно {_credits_ru(cost)}. "
                    f"Сейчас у вас {_credits_ru(balance)}. Пополнить: /pay"
                ),
            )
        if limit > 0:
            if balance <= 0:
                return ConsumeResult(
                    ok=False,
                    reason="daily_limit",
                    message=(
                        "На сегодня бесплатная попытка уже использована. "
                        "Можно продолжить с кредитами или Pro — /pay"
                    ),
                )
            return ConsumeResult(
                ok=False,
                reason="daily_limit",
                message=(
                    f"На сегодня бесплатная попытка уже использована. "
                    f"Нужно ещё {_credits_ru(cost)}, сейчас {_credits_ru(balance)}. "
                    f"Продолжить: /pay"
                ),
            )
        return ConsumeResult(
            ok=False,
            reason="no_credits",
            message=(
                f"Не хватает кредитов: нужно {_credits_ru(cost)}, "
                f"сейчас {_credits_ru(balance)}. Пополнить: /pay"
            ),
        )


def _bump_daily_counter(telegram_id: int, action: Action) -> None:
    """Увеличить дневной счётчик без проверки лимита (для open access)."""
    col = _daily_column(action)
    with _lock, connect() as conn:
        _reset_daily_if_needed(conn, telegram_id)
        conn.execute(
            f"UPDATE wallets SET {col} = {col} + 1 WHERE telegram_id = ?",
            (telegram_id,),
        )
        _record_usage_conn(conn, telegram_id, action)
        conn.commit()


def refund_consume(
    telegram_id: int,
    result: ConsumeResult,
    action: Action | None = None,
) -> None:
    """Undo a successful consume when the operation failed before delivering value."""
    if not result.ok or not result.charged:
        return
    _ensure_init()
    with _lock, connect() as conn:
        if result.charged == "credits":
            if result.amount <= 0:
                return
            conn.execute(
                "UPDATE wallets SET credits_balance = credits_balance + ? WHERE telegram_id = ?",
                (result.amount, telegram_id),
            )
        elif result.charged in {"daily", "open"} and action is not None:
            # open access тоже двигает дневные счётчики — откатываем при сбое
            col = _daily_column(action)
            conn.execute(
                f"UPDATE wallets SET {col} = CASE WHEN {col} > 0 THEN {col} - 1 ELSE 0 END "
                "WHERE telegram_id = ?",
                (telegram_id,),
            )
        else:
            return
        conn.commit()


def create_order(
    telegram_id: int,
    sku_id: str,
    provider: Rail,
    language_code: str | None = None,
) -> dict[str, Any]:
    ensure_user(telegram_id, language_code)
    sku = get_sku(sku_id)
    if provider == "unitpay":
        amount = float(sku.price_rub)
        currency = "RUB"
    else:
        amount = float(sku.price_stars)
        currency = "XTR"
    order_id = f"ord_{uuid.uuid4().hex[:16]}"
    now = _iso(_now())
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO orders (order_id, telegram_id, sku, amount, currency, provider, "
            "status, created_at, paid_at) VALUES (?, ?, ?, ?, ?, ?, 'created', ?, NULL)",
            (order_id, telegram_id, sku_id, amount, currency, provider, now),
        )
        conn.commit()
    return {
        "order_id": order_id,
        "telegram_id": telegram_id,
        "sku": sku_id,
        "amount": amount,
        "currency": currency,
        "provider": provider,
        "status": "created",
        "sku_obj": sku,
    }


def get_order(order_id: str) -> dict[str, Any] | None:
    _ensure_init()
    with _lock, connect() as conn:
        row = conn.execute(
            "SELECT * FROM orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if row is None:
            return None
        return dict(row)


def mark_order_pending(order_id: str) -> None:
    _ensure_init()
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE orders SET status = 'pending' WHERE order_id = ? AND status = 'created'",
            (order_id,),
        )
        conn.commit()


def grant_order(
    order_id: str,
    *,
    provider: str,
    provider_payment_id: str,
    raw: dict[str, Any] | str | None = None,
) -> dict[str, Any]:
    """Idempotently grant entitlements for a paid order."""
    _ensure_init()
    raw_text = raw if isinstance(raw, str) else json.dumps(raw or {}, ensure_ascii=False)
    with _lock, connect() as conn:
        existing = conn.execute(
            "SELECT order_id FROM payments WHERE provider = ? AND provider_payment_id = ?",
            (provider, provider_payment_id),
        ).fetchone()
        if existing is not None:
            order = conn.execute(
                "SELECT * FROM orders WHERE order_id = ?",
                (existing["order_id"],),
            ).fetchone()
            return {"ok": True, "duplicate": True, "order": dict(order) if order else None}

        order = conn.execute(
            "SELECT * FROM orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        if order is None:
            return {"ok": False, "error": "order_not_found"}

        if provider and order["provider"] != provider:
            return {"ok": False, "error": "provider_mismatch"}

        if order["status"] == "paid":
            conn.execute(
                "INSERT OR IGNORE INTO payments (provider, provider_payment_id, order_id, raw, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (provider, provider_payment_id, order_id, raw_text, _iso(_now())),
            )
            conn.commit()
            return {"ok": True, "duplicate": True, "order": dict(order)}

        sku = get_sku(order["sku"])
        telegram_id = int(order["telegram_id"])
        now = _now()
        paid_at = _iso(now)

        if sku.days > 0:
            sub = conn.execute(
                "SELECT expires_at FROM subscriptions WHERE telegram_id = ?",
                (telegram_id,),
            ).fetchone()
            base = _parse_iso(sub["expires_at"] if sub else None)
            if base is None or base < now:
                base = now
            expires = base + timedelta(days=sku.days)
            conn.execute(
                "UPDATE subscriptions SET tier = 'pro', expires_at = ?, source = ?, "
                "external_id = ? WHERE telegram_id = ?",
                (_iso(expires), provider, provider_payment_id, telegram_id),
            )

        if sku.credits > 0:
            conn.execute(
                "UPDATE wallets SET credits_balance = credits_balance + ? WHERE telegram_id = ?",
                (sku.credits, telegram_id),
            )

        conn.execute(
            "UPDATE orders SET status = 'paid', paid_at = ? WHERE order_id = ?",
            (paid_at, order_id),
        )
        conn.execute(
            "INSERT INTO payments (provider, provider_payment_id, order_id, raw, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (provider, provider_payment_id, order_id, raw_text, paid_at),
        )
        conn.commit()
        refreshed = conn.execute(
            "SELECT * FROM orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return {"ok": True, "duplicate": False, "order": dict(refreshed), "sku": sku}


@dataclass
class ActionCounts:
    ask: int = 0
    summary: int = 0
    card: int = 0
    image: int = 0
    write: int = 0
    edit: int = 0

    @property
    def total(self) -> int:
        return (
            self.ask + self.summary + self.card + self.image + self.write + self.edit
        )


@dataclass
class TopUser:
    telegram_id: int
    counts: ActionCounts


@dataclass
class PeriodStats:
    actions: ActionCounts
    active_users: int
    top: list[TopUser]


@dataclass
class AdminStats:
    users_total: int
    users_new_today: int
    today: PeriodStats
    days7: PeriodStats
    all_time: PeriodStats
    paid_orders: int


def _counts_from_row(row: Any) -> ActionCounts:
    if row is None:
        return ActionCounts()
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    return ActionCounts(
        ask=int(row["ask"] or 0),
        summary=int(row["summary"] or 0),
        card=int(row["card"] or 0),
        image=int(row["image"] or 0) if "image" in keys else 0,
        write=int(row["write"] or 0),
        edit=int(row["edit"] or 0),
    )


def _period_stats(
    conn: Any, *, day_from: str | None, day_to: str | None, top_n: int
) -> PeriodStats:
    where = []
    params: list[Any] = []
    if day_from is not None:
        where.append("day >= ?")
        params.append(day_from)
    if day_to is not None:
        where.append("day <= ?")
        params.append(day_to)
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    sums = conn.execute(
        "SELECT COALESCE(SUM(ask),0) AS ask, COALESCE(SUM(summary),0) AS summary, "
        "COALESCE(SUM(card),0) AS card, COALESCE(SUM(image),0) AS image, "
        'COALESCE(SUM("write"),0) AS "write", COALESCE(SUM(edit),0) AS edit '
        f"FROM usage_daily{clause}",
        params,
    ).fetchone()
    actions = _counts_from_row(sums)

    active_row = conn.execute(
        "SELECT COUNT(*) AS n FROM ("
        "SELECT telegram_id FROM usage_daily"
        f"{clause} "
        "GROUP BY telegram_id "
        'HAVING SUM(ask+summary+card+image+"write"+edit) > 0'
        ")",
        params,
    ).fetchone()
    active_users = int(active_row["n"] if active_row else 0)

    top_rows = conn.execute(
        "SELECT telegram_id, "
        "SUM(ask) AS ask, SUM(summary) AS summary, SUM(card) AS card, "
        'SUM(image) AS image, SUM("write") AS "write", SUM(edit) AS edit, '
        'SUM(ask+summary+card+image+"write"+edit) AS total '
        f"FROM usage_daily{clause} "
        "GROUP BY telegram_id "
        "HAVING total > 0 "
        "ORDER BY total DESC, telegram_id ASC "
        "LIMIT ?",
        [*params, top_n],
    ).fetchall()
    top = [
        TopUser(telegram_id=int(r["telegram_id"]), counts=_counts_from_row(r))
        for r in top_rows
    ]
    return PeriodStats(actions=actions, active_users=active_users, top=top)


def get_admin_stats(top_n: int = 10) -> AdminStats:
    """Aggregate users + usage_daily for admin /stats."""
    _ensure_init()
    today = _today()
    day_7 = (_now().date() - timedelta(days=6)).isoformat()
    with _lock, connect() as conn:
        users_total = int(
            conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        )
        users_new_today = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM users WHERE created_at >= ?",
                (today,),
            ).fetchone()["n"]
        )
        paid_orders = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM orders WHERE status = 'paid'"
            ).fetchone()["n"]
        )
        today_stats = _period_stats(conn, day_from=today, day_to=today, top_n=top_n)
        days7 = _period_stats(conn, day_from=day_7, day_to=today, top_n=top_n)
        all_time = _period_stats(conn, day_from=None, day_to=None, top_n=top_n)
    return AdminStats(
        users_total=users_total,
        users_new_today=users_new_today,
        today=today_stats,
        days7=days7,
        all_time=all_time,
        paid_orders=paid_orders,
    )


def _fmt_actions(c: ActionCounts) -> str:
    parts = []
    if c.ask:
        parts.append(f"ask:{c.ask}")
    if c.summary:
        parts.append(f"summary:{c.summary}")
    if c.card:
        parts.append(f"card:{c.card}")
    if c.image:
        parts.append(f"image:{c.image}")
    if c.write:
        parts.append(f"write:{c.write}")
    if c.edit:
        parts.append(f"edit:{c.edit}")
    detail = " ".join(parts) if parts else "—"
    return f"{c.total} ({detail})"


def _fmt_top(title: str, users: list[TopUser]) -> str:
    if not users:
        return f"{title}\n(none)"
    lines = [title]
    for i, u in enumerate(users, 1):
        lines.append(f"{i}. id={u.telegram_id} — {_fmt_actions(u.counts)}")
    return "\n".join(lines)


def format_admin_stats(stats: AdminStats) -> str:
    t, w, a = stats.today, stats.days7, stats.all_time
    blocks = [
        f"Users: {stats.users_total} (new today: {stats.users_new_today})",
        f"Active: today {t.active_users} | 7d {w.active_users}",
        f"Actions today: {_fmt_actions(t.actions)}",
        f"Actions 7d: {_fmt_actions(w.actions)}",
        f"Actions all: {_fmt_actions(a.actions)}",
        f"Paid orders: {stats.paid_orders}",
        "",
        _fmt_top("Top today:", t.top),
        "",
        _fmt_top("Top 7d:", w.top),
        "",
        _fmt_top("Top all:", a.top),
    ]
    return "\n".join(blocks)


def admin_grant_credits(telegram_id: int, credits: int, language_code: str | None = None) -> None:
    ensure_user(telegram_id, language_code)
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE wallets SET credits_balance = credits_balance + ? WHERE telegram_id = ?",
            (credits, telegram_id),
        )
        conn.commit()


def admin_grant_pro(
    telegram_id: int,
    days: int = 30,
    language_code: str | None = None,
    credits: int | None = None,
) -> None:
    ensure_user(telegram_id, language_code)
    pro_credits = get_sku("pro_month").credits if credits is None else credits
    with _lock, connect() as conn:
        now = _now()
        sub = conn.execute(
            "SELECT expires_at FROM subscriptions WHERE telegram_id = ?",
            (telegram_id,),
        ).fetchone()
        base = _parse_iso(sub["expires_at"] if sub else None)
        if base is None or base < now:
            base = now
        expires = base + timedelta(days=days)
        conn.execute(
            "UPDATE subscriptions SET tier = 'pro', expires_at = ?, source = 'admin', "
            "external_id = NULL WHERE telegram_id = ?",
            (_iso(expires), telegram_id),
        )
        if pro_credits > 0:
            conn.execute(
                "UPDATE wallets SET credits_balance = credits_balance + ? WHERE telegram_id = ?",
                (pro_credits, telegram_id),
            )
        conn.commit()


def fulfill_stars_payment(
    *,
    order_id: str,
    telegram_id: int,
    charge_id: str,
    is_recurring: bool = False,
    is_first_recurring: bool = False,
    subscription_expiration_date: int | None = None,
    raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Grant first Stars payment or renew Pro on recurring charge."""
    payment_key = charge_id
    # First charge of a subscription is a normal grant, not a renewal.
    renewing = bool(is_recurring) and not bool(is_first_recurring)
    if renewing and subscription_expiration_date:
        payment_key = f"{charge_id}:{subscription_expiration_date}"
    elif renewing:
        # Stable per-day key so Telegram retries stay idempotent.
        payment_key = f"{charge_id}:renew:{_today()}"

    order = get_order(order_id)
    if order is None:
        return {"ok": False, "error": "order_not_found"}
    if int(order["telegram_id"]) != int(telegram_id):
        return {"ok": False, "error": "order_user_mismatch"}
    if order["provider"] != "stars":
        return {"ok": False, "error": "provider_mismatch"}

    # Recurring renewals: order already paid — extend without creating a new order
    if renewing and order["status"] == "paid":
        _ensure_init()
        sku = get_sku(order["sku"])
        with _lock, connect() as conn:
            existing = conn.execute(
                "SELECT id FROM payments WHERE provider = ? AND provider_payment_id = ?",
                ("stars", payment_key),
            ).fetchone()
            if existing is not None:
                return {"ok": True, "duplicate": True, "order": order}

            now = _now()
            if subscription_expiration_date:
                expires = datetime.fromtimestamp(
                    int(subscription_expiration_date), tz=timezone.utc
                )
            else:
                base = now
                sub = conn.execute(
                    "SELECT expires_at FROM subscriptions WHERE telegram_id = ?",
                    (telegram_id,),
                ).fetchone()
                prev = _parse_iso(sub["expires_at"] if sub else None)
                if prev and prev > now:
                    base = prev
                expires = base + timedelta(days=sku.days or 30)

            conn.execute(
                "UPDATE subscriptions SET tier = 'pro', expires_at = ?, source = 'stars', "
                "external_id = ? WHERE telegram_id = ?",
                (_iso(expires), charge_id, telegram_id),
            )
            if sku.credits > 0:
                conn.execute(
                    "UPDATE wallets SET credits_balance = credits_balance + ? "
                    "WHERE telegram_id = ?",
                    (sku.credits, telegram_id),
                )
            conn.execute(
                "INSERT INTO payments (provider, provider_payment_id, order_id, raw, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    "stars",
                    payment_key,
                    order_id,
                    json.dumps(raw or {}, ensure_ascii=False),
                    _iso(now),
                ),
            )
            conn.commit()
        return {"ok": True, "duplicate": False, "renewed": True, "order": order}

    return grant_order(
        order_id,
        provider="stars",
        provider_payment_id=payment_key,
        raw=raw,
    )
