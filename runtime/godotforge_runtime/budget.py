"""BudgetMeter (ROADMAP A4-3, DESIGN 11.4): what a task costs, and stopping when a limit is reached.

After every model call the usage is priced from the model profile's price (per million tokens; cache hits
at "cached_input_per_mtok" when the provider reports them, else at the input price) and added to the task
and to the project's spending of the day (UTC). Before every model call the limits are checked:
  task         money for this task (one turn of a session, including its waits)
  day          money for the project per day
  task_tokens  tokens per task, for models without a price (local models, or a cloud model whose price is
               not known) - a money limit cannot be applied to them
A limit in one currency only counts spending in that currency. The check happens before a call, so one call
can go past a limit; the task then stops before the next. Limits: Store.budget_limits (policy.update)."""

from __future__ import annotations

import datetime

from .i18n import tr


def today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


class BudgetMeter:
    def __init__(self, store, price: dict | None):
        self.store = store
        self.price = price if self._valid(price) else None
        self.tokens_in = self.tokens_out = self.cached_in = 0
        self.amount = 0.0

    @staticmethod
    def _valid(p) -> bool:
        return isinstance(p, dict) and isinstance(p.get("currency"), str) and all(
            isinstance(p.get(k), (int, float)) for k in ("input_per_mtok", "output_per_mtok"))

    @property
    def currency(self) -> str | None:
        return self.price["currency"] if self.price else None

    def limits(self) -> dict:
        return self.store.budget_limits() if self.store is not None else {"task": None, "day": None, "task_tokens": None}

    def add(self, usage: dict) -> float:
        """Count one model call; returns its cost (0 without a price)."""
        tin = int(usage.get("prompt_tokens", 0) or 0)
        tout = int(usage.get("completion_tokens", 0) or 0)
        cached = min(int(usage.get("cache_read_tokens", 0) or 0), tin)
        self.tokens_in += tin
        self.tokens_out += tout
        self.cached_in += cached
        cost = 0.0
        if self.price:
            p = self.price
            cached_price = p.get("cached_input_per_mtok", p["input_per_mtok"])
            cost = ((tin - cached) * p["input_per_mtok"] + cached * cached_price + tout * p["output_per_mtok"]) / 1e6
            self.amount += cost
        if self.store is not None:
            self.store.add_spend(today(), self.currency, cost, tin + tout)
        return cost

    def exceeded(self) -> str | None:
        """Why the next model call must not be made, or None."""
        lim = self.limits()
        if self.price:
            cur = self.currency
            task, day = lim.get("task"), lim.get("day")
            if task and task.get("currency") == cur and self.amount >= float(task["amount"]):
                return tr("本任务的费用已达到上限 {0} {1}（已用 {2:.4f} {3}）", task['amount'], cur, self.amount, cur)
            if day and day.get("currency") == cur and self.store is not None:
                spent = self.store.spend(today())["amounts"].get(cur, 0.0)
                if spent >= float(day["amount"]):
                    return tr("本项目今天的费用已达到上限 {0} {1}（已用 {2:.4f} {3}）", day['amount'], cur, spent, cur)
        elif lim.get("task_tokens") and self.tokens_in + self.tokens_out >= int(lim["task_tokens"]):
            return tr("本任务的 token 已达到上限 {0}（已用 {1}）", lim['task_tokens'], self.tokens_in + self.tokens_out)
        return None

    def cost(self, limit: str | None = None) -> dict:
        """task.event "budget" cost field."""
        out = {"tokens_in": self.tokens_in, "tokens_out": self.tokens_out, "cached_in": self.cached_in}
        if self.price:
            out["amount"] = {"amount": round(self.amount, 6), "currency": self.currency}
            if self.store is not None:
                out["today"] = {"amount": round(self.store.spend(today())["amounts"].get(self.currency, 0.0), 6),
                                "currency": self.currency}
        if limit:
            out["limit"] = limit[:200]
        return out


def state(store) -> dict:
    """policy.get budget: limits and today's spending."""
    s = store.spend(today())
    spent = None
    if len(s["amounts"]) == 1:
        (cur, amount), = s["amounts"].items()
        spent = {"amount": round(amount, 6), "currency": cur}
    limits = {k: v for k, v in store.budget_limits().items() if k in ("task", "day", "task_tokens")}
    return {"limits": limits, "today": {"date": today(), "spent": spent, "tokens": int(s["tokens"])}}
