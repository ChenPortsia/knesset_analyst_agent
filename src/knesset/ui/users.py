"""UI users (argon2 passwords), their limits and usage, feedback, and the admin reports.
Everything here runs as ui_app on schema `app`."""

from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from knesset.config import settings
from knesset.db import connect
from knesset.log import log

hasher = PasswordHasher()


def rows(sql: str, params: dict | None = None) -> list[dict[str, Any]]:
    with connect("ui_app") as conn:
        cur = conn.execute(sql, params or {})
        if cur.description is None:
            return []
        names = [c.name for c in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def add(email: str, name: str, password: str, role: str = "member") -> int:
    s = settings()
    return rows(
        """insert into app.users (email, display_name, password_hash, role,
                                  daily_question_limit, monthly_budget_usd)
           values (%(e)s, %(n)s, %(h)s, %(r)s, %(d)s, %(m)s) returning user_id""",
        {"e": email.lower(), "n": name, "h": hasher.hash(password), "r": role,
         "d": s.ui_daily_questions, "m": s.ui_monthly_budget_usd},
    )[0]["user_id"]  # fmt: skip


def update(email: str, **fields: Any) -> bool:
    """Set `active`, `daily_question_limit`, `monthly_budget_usd` or `role`; False if no user."""
    allowed = {"active", "daily_question_limit", "monthly_budget_usd", "role"}
    if not fields or set(fields) - allowed:
        raise ValueError(f"fields must be among {sorted(allowed)}")
    sets = ", ".join(f"{k} = %({k})s" for k in fields)
    found = rows(f"update app.users set {sets} where email = %(e)s returning user_id",
                 fields | {"e": email.lower()})  # fmt: skip
    return bool(found)


def login(email: str, password: str) -> dict | None:
    """The active user with this email and password, or None."""
    found = rows("select * from app.users where email = %(e)s and active", {"e": email.lower()})
    if not found:
        return None
    try:
        hasher.verify(found[0]["password_hash"], password)
    except VerificationError:
        return None
    return {k: v for k, v in found[0].items() if k != "password_hash"}


def blocked(user_id: int) -> str | None:
    """Why this user may not ask now (daily question cap or monthly budget), or None."""
    r = rows(
        """select u.daily_question_limit as daily, u.monthly_budget_usd as budget,
                  coalesce(sum(g.questions) filter (where g.day = current_date), 0) as today,
                  coalesce(sum(g.cost_usd), 0) as month
           from app.users u left join app.usage g
             on g.user_id = u.user_id and g.day >= date_trunc('month', current_date)
           where u.user_id = %(u)s group by u.user_id""",
        {"u": user_id},
    )[0]
    if r["today"] >= r["daily"]:
        return f"You reached your daily limit of {r['daily']} questions. Try again tomorrow."
    if r["month"] >= r["budget"]:
        return (f"This month's questions cost ${r['month']:.2f}, your budget of ${r['budget']:.2f}."
                " Ask the admin to raise it, or wait for next month.")  # fmt: skip
    return None


def month_total() -> float:
    r = rows("select coalesce(sum(cost_usd), 0) as usd from app.usage"
             " where day >= date_trunc('month', current_date)")  # fmt: skip
    return float(r[0]["usd"])


def record(user_id: int, usage: dict) -> None:
    """Count one question and its cost; warn once when all users together pass the alert."""
    before = month_total()
    rows(
        """insert into app.usage as g (user_id, day, questions, tokens_in, tokens_out, cost_usd)
           values (%(u)s, current_date, 1, %(i)s, %(o)s, %(c)s)
           on conflict (user_id, day) do update set questions = g.questions + 1,
               tokens_in = g.tokens_in + excluded.tokens_in,
               tokens_out = g.tokens_out + excluded.tokens_out,
               cost_usd = g.cost_usd + excluded.cost_usd""",
        {"u": user_id, "i": usage.get("tokens_in", 0), "o": usage.get("tokens_out", 0),
         "c": usage.get("cost_usd", 0.0)},
    )  # fmt: skip
    limit = settings().ui_alert_monthly_usd
    if before < limit <= before + usage.get("cost_usd", 0.0):
        month = round(before + usage["cost_usd"], 2)
        log.warning("ui_monthly_alert", month_usd=month, alert_usd=limit)
        from knesset import alert

        body = f"This month's questions cost ${month:.2f}, past the ${limit:.0f} alert."
        alert.send("knesset UI: monthly cost alert", body)


def feedback(user_id: int | None, thread_id: str, message_id: str, trace_id: str | None,
             rating: int, comment: str | None) -> None:  # fmt: skip
    """Thumbs up (1) or down (-1) on one answer, with the answer's trace; a new rating replaces
    the old one."""
    rows(
        """insert into app.feedback (user_id, thread_id, message_id, trace_id, rating, comment)
           values (%(u)s, %(t)s, %(m)s, %(tr)s, %(r)s, %(c)s)
           on conflict (message_id) do update set rating = excluded.rating,
               comment = excluded.comment, created_at = now()""",
        {"u": user_id, "t": thread_id, "m": message_id, "tr": trace_id, "r": rating,
         "c": comment or None},
    )  # fmt: skip


def trace_of(step_id: str) -> str | None:
    """The trace of the answer a feedback is for: Chainlit rates the `on_message` run step,
    whose child message carries the trace id in its metadata."""
    found = rows(
        """select metadata->>'trace_id' as trace_id from app."Step"
           where (id = %(s)s or "parentId" = %(s)s) and metadata ? 'trace_id'
           order by "createdAt" desc limit 1""",
        {"s": step_id},
    )
    return found[0]["trace_id"] if found else None


def usage_report() -> list[dict]:
    """Per user this month: questions, cost, budget left, feedback."""
    return rows(
        """select u.email, u.role, u.active, coalesce(sum(g.questions), 0) as questions,
                  round(coalesce(sum(g.cost_usd), 0), 3) as cost_usd, u.monthly_budget_usd,
                  u.daily_question_limit,
                  (select count(*) from app.feedback f where f.user_id = u.user_id) as feedback
           from app.users u left join app.usage g
             on g.user_id = u.user_id and g.day >= date_trunc('month', current_date)
           group by u.user_id order by cost_usd desc, u.email"""
    )


def feedback_report(limit: int = 50) -> list[dict]:
    return rows(
        """select f.created_at, u.email, f.rating, f.comment, f.trace_id, f.thread_id
           from app.feedback f left join app.users u using (user_id)
           order by f.created_at desc limit %(n)s""",
        {"n": limit},
    )
