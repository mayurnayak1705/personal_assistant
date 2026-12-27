from fastmcp import FastMCP
import os
import json
from datetime import date as date_type, datetime
from decimal import Decimal
from typing import Optional
from psycopg.types.json import Jsonb
from app.features.expenses.store import get_expense_connection as get_connection, init_expense_schema

CATEGORIES_PATH = os.path.join(os.path.dirname(__file__), "server", "categories.json")

mcp = FastMCP("ExpenseTracker")

def init_db():
    init_expense_schema()

init_db()

EXPENSE_COLUMNS = ("id", "date", "amount", "category", "subcategory", "note")


def _row_to_dict(row):
    if not row:
        return None
    result = dict(zip(EXPENSE_COLUMNS, row))
    if hasattr(result.get("date"), "isoformat"):
        result["date"] = result["date"].isoformat()
    if isinstance(result.get("amount"), Decimal):
        result["amount"] = float(result["amount"])
    return result


def _normalize_row(row: dict) -> dict:
    return {
        key: value.isoformat() if isinstance(value, (date_type, datetime))
        else float(value) if isinstance(value, Decimal)
        else value
        for key, value in row.items()
    }


def _get_expense(connection, expense_id):
    row = connection.execute(
        "SELECT id, date, amount, category, subcategory, note FROM expenses WHERE id = %s",
        (expense_id,),
    ).fetchone()
    return _row_to_dict(row)


def _record_action(connection, action_type, entity_id, before=None, after=None):
    connection.execute(
        """INSERT INTO expense_action_history(action_type, entity_id, before_json, after_json)
           VALUES (%s, %s, %s, %s)""",
        (
            action_type,
            entity_id,
            Jsonb(before) if before is not None else None,
            Jsonb(after) if after is not None else None,
        ),
    )


def _valid_date(value):
    datetime.strptime(value, "%Y-%m-%d")
    return value


def _expense_report(connection, start_date, end_date, category=None,
                    min_amount=None, max_amount=None, query=None,
                    granularity="daily", limit=10):
    _valid_date(start_date)
    _valid_date(end_date)
    if start_date > end_date:
        raise ValueError("start_date must be on or before end_date")

    conditions = ["date BETWEEN %s AND %s"]
    params = [start_date, end_date]
    if category:
        conditions.append("LOWER(category) = LOWER(%s)")
        params.append(category)
    if min_amount is not None:
        conditions.append("amount >= %s")
        params.append(float(min_amount))
    if max_amount is not None:
        conditions.append("amount <= %s")
        params.append(float(max_amount))
    if query:
        conditions.append("(LOWER(category) LIKE %s OR LOWER(subcategory) LIKE %s OR LOWER(note) LIKE %s)")
        like = f"%{query.lower()}%"
        params.extend([like, like, like])
    where = " AND ".join(conditions)

    rows = connection.execute(
        f"""SELECT id, date, amount, category, subcategory, note
            FROM expenses WHERE {where}
            ORDER BY date DESC, id DESC""",
        params,
    ).fetchall()
    transactions = [_row_to_dict(row) for row in rows]
    total = sum(float(item["amount"]) for item in transactions)
    day_count = (date_type.fromisoformat(end_date) - date_type.fromisoformat(start_date)).days + 1

    category_totals = {}
    category_counts = {}
    for item in transactions:
        label = item["category"] or "Uncategorised"
        category_totals[label] = category_totals.get(label, 0) + float(item["amount"])
        category_counts[label] = category_counts.get(label, 0) + 1
    category_breakdown = [
        {"label": label, "value": round(value, 2), "count": category_counts[label]}
        for label, value in sorted(category_totals.items(), key=lambda pair: pair[1], reverse=True)
    ]

    trend_totals = {}
    for item in transactions:
        expense_date = date_type.fromisoformat(item["date"])
        if granularity == "monthly":
            label = expense_date.strftime("%Y-%m")
        elif granularity == "weekly":
            iso_year, iso_week, _ = expense_date.isocalendar()
            label = f"{iso_year}-W{iso_week:02d}"
        else:
            label = item["date"]
        trend_totals[label] = trend_totals.get(label, 0) + float(item["amount"])
    spending_trend = [
        {"label": label, "value": round(value, 2)}
        for label, value in sorted(trend_totals.items())
    ]

    income = float(connection.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE date BETWEEN %s AND %s",
        (start_date, end_date),
    ).fetchone()[0])
    budget_row = connection.execute(
        """SELECT amount, category FROM expense_budgets
           WHERE start_date <= %s AND end_date >= %s
             AND ((%s IS NULL AND category IS NULL) OR LOWER(category) = LOWER(%s))
           ORDER BY id DESC LIMIT 1""",
        (start_date, end_date, category, category),
    ).fetchone()
    budget = float(budget_row[0]) if budget_row else None
    highest = max(transactions, key=lambda item: float(item["amount"]), default=None)
    bounded_limit = max(1, min(int(limit), 25))

    return {
        "artifact_type": "expense_report",
        "currency": "INR",
        "period": {"start_date": start_date, "end_date": end_date},
        "filters": {
            "category": category,
            "min_amount": min_amount,
            "max_amount": max_amount,
            "query": query,
            "granularity": granularity,
        },
        "summary": {
            "total_expenses": round(total, 2),
            "total_income": round(income, 2),
            "remaining_income": round(income - total, 2),
            "transaction_count": len(transactions),
            "average_daily_spending": round(total / day_count, 2),
            "highest_expense": highest,
            "budget": round(budget, 2) if budget is not None else None,
            "budget_utilisation_percent": round((total / budget) * 100, 1) if budget else None,
        },
        "category_breakdown": category_breakdown,
        "spending_trend": spending_trend,
        "transactions": transactions[:bounded_limit],
        "omitted_count": max(0, len(transactions) - bounded_limit),
    }

@mcp.tool()
def add_expense(date, amount, category, subcategory="", note=""):
    '''Add a new expense entry to the database.'''
    with get_connection() as c:
        cur = c.execute(
            "INSERT INTO expenses(date, amount, category, subcategory, note) VALUES (%s,%s,%s,%s,%s) RETURNING id",
            (date, amount, category, subcategory, note)
        )
        expense_id = cur.fetchone()[0]
        expense = _get_expense(c, expense_id)
        _record_action(c, "add", expense_id, after=expense)
        return {"status": "ok", "id": expense_id, "currency": "INR", "expense": expense}

@mcp.tool()
def delete_expense(expense_id):
    '''Delete an expense entry by its ID.'''
    with get_connection() as c:
        existing = _get_expense(c, expense_id)
        if not existing:
            return {"status": "error", "message": "Expense not found."}
        cur = c.execute("DELETE FROM expenses WHERE id = %s", (expense_id,))
        _record_action(c, "delete", expense_id, before=existing)
        return {"status": "ok", "deleted": cur.rowcount, "currency": "INR", "expense": existing}

@mcp.tool()
def edit_expense(expense_id, date=None, amount=None, category=None, subcategory=None, note=None):
    '''Edit an existing expense entry by its ID. Only provided fields will be updated.'''
    fields = []
    values = []
    if date is not None:
        fields.append("date = %s")
        values.append(date)
    if amount is not None:
        fields.append("amount = %s")
        values.append(amount)
    if category is not None:
        fields.append("category = %s")
        values.append(category)
    if subcategory is not None:
        fields.append("subcategory = %s")
        values.append(subcategory)
    if note is not None:
        fields.append("note = %s")
        values.append(note)
    if not fields:
        return {"status": "error", "message": "No fields to update."}
    values.append(expense_id)
    with get_connection() as c:
        before = _get_expense(c, expense_id)
        if not before:
            return {"status": "error", "message": "Expense not found."}
        c.execute(f"UPDATE expenses SET {', '.join(fields)} WHERE id = %s", values)
        after = _get_expense(c, expense_id)
        _record_action(c, "edit", expense_id, before=before, after=after)
        return {"status": "ok", "currency": "INR", "expense": after}

@mcp.tool()
def list_expenses(start_date, end_date):
    '''List expense entries within an inclusive date range.'''
    with get_connection() as c:
        cur = c.execute(
            """
            SELECT id, date, amount, category, subcategory, note
            FROM expenses
            WHERE date BETWEEN %s AND %s
            ORDER BY id ASC
            """,
            (start_date, end_date)
        )
        cols = [d[0] for d in cur.description]
        return [_normalize_row(dict(zip(cols, r))) for r in cur.fetchall()]

@mcp.tool()
def summarize(start_date, end_date, category=None):
    '''Summarize expenses by category within an inclusive date range.'''
    with get_connection() as c:
        query = (
            """
            SELECT category, SUM(amount) AS total_amount
            FROM expenses
            WHERE date BETWEEN %s AND %s
            """
        )
        params = [start_date, end_date]
        if category:
            query += " AND category = %s"
            params.append(category)
        query += " GROUP BY category ORDER BY category ASC"
        cur = c.execute(query, params)
        cols = [d[0] for d in cur.description]
        return [_normalize_row(dict(zip(cols, r))) for r in cur.fetchall()]


@mcp.tool()
def search_expenses(
    start_date: str,
    end_date: str,
    query: Optional[str] = None,
    category: Optional[str] = None,
    min_amount: Optional[float] = None,
    max_amount: Optional[float] = None,
    limit: int = 10,
):
    '''Search and filter expenses by date, text, category, and amount. Returns at most 25 rows plus an aggregate report.'''
    with get_connection() as c:
        return _expense_report(
            c, start_date, end_date, category=category,
            min_amount=min_amount, max_amount=max_amount,
            query=query, granularity="daily", limit=limit,
        )


@mcp.tool()
def expense_report(
    start_date: str,
    end_date: str,
    granularity: str = "daily",
    category: Optional[str] = None,
    limit: int = 10,
):
    '''Create a structured INR expense report with totals, income balance, category breakdown, budget usage, trend, and a short transaction preview. Use daily, weekly, or monthly granularity.'''
    if granularity not in {"daily", "weekly", "monthly"}:
        return {"status": "error", "message": "granularity must be daily, weekly, or monthly"}
    with get_connection() as c:
        return _expense_report(
            c, start_date, end_date, category=category,
            granularity=granularity, limit=limit,
        )


@mcp.tool()
def set_budget(start_date: str, end_date: str, amount: float, category: Optional[str] = None):
    '''Set an INR budget for a date range, optionally for one category.'''
    _valid_date(start_date)
    _valid_date(end_date)
    if start_date > end_date or float(amount) <= 0:
        return {"status": "error", "message": "Use a valid date range and a budget greater than zero."}
    with get_connection() as c:
        cur = c.execute(
            "INSERT INTO expense_budgets(start_date, end_date, amount, category) VALUES (%s, %s, %s, %s) RETURNING id",
            (start_date, end_date, float(amount), category),
        )
        return {"status": "ok", "id": cur.fetchone()[0], "currency": "INR"}


@mcp.tool()
def undo_latest_expense_action():
    '''Undo the latest add, edit, or delete expense action.'''
    with get_connection() as c:
        row = c.execute(
            """SELECT id, action_type, entity_id, before_json, after_json
               FROM expense_action_history ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        if not row:
            return {"status": "error", "message": "There is no expense action to undo."}
        history_id, action_type, entity_id, before_json, _ = row
        before = json.loads(before_json) if isinstance(before_json, str) else before_json
        if action_type == "add":
            c.execute("DELETE FROM expenses WHERE id = %s", (entity_id,))
        elif action_type == "delete" and before:
            c.execute(
                """INSERT INTO expenses(id, date, amount, category, subcategory, note)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET date=EXCLUDED.date, amount=EXCLUDED.amount,
                     category=EXCLUDED.category, subcategory=EXCLUDED.subcategory, note=EXCLUDED.note""",
                tuple(before[key] for key in EXPENSE_COLUMNS),
            )
        elif action_type == "edit" and before:
            c.execute(
                """UPDATE expenses SET date=%s, amount=%s, category=%s, subcategory=%s, note=%s
                   WHERE id=%s""",
                (
                    before["date"], before["amount"], before["category"],
                    before["subcategory"], before["note"], entity_id,
                ),
            )
        c.execute("DELETE FROM expense_action_history WHERE id = %s", (history_id,))
        return {
            "status": "ok",
            "undone_action": action_type,
            "expense_id": entity_id,
            "currency": "INR",
        }

@mcp.tool()
def add_credit(date, amount, category, note=""):
    '''Add a new credit (income) entry to the database.'''
    with get_connection() as c:
        cur = c.execute(
            "INSERT INTO credits(date, amount, category, note) VALUES (%s,%s,%s,%s) RETURNING id",
            (date, amount, category, note)
        )
        return {"status": "ok", "id": cur.fetchone()[0], "currency": "INR"}

@mcp.tool()
def list_credits(start_date, end_date):
    '''List credit (income) entries within an inclusive date range.'''
    with get_connection() as c:
        cur = c.execute(
            """
            SELECT id, date, amount, category, note
            FROM credits
            WHERE date BETWEEN %s AND %s
            ORDER BY id ASC
            """,
            (start_date, end_date)
        )
        cols = [d[0] for d in cur.description]
        return [_normalize_row(dict(zip(cols, r))) for r in cur.fetchall()]

@mcp.tool()
def summarize_credits(start_date, end_date, category=None):
    '''Summarize credits by category within an inclusive date range.'''
    with get_connection() as c:
        query = (
            """
            SELECT category, SUM(amount) AS total_amount
            FROM credits
            WHERE date BETWEEN %s AND %s
            """
        )
        params = [start_date, end_date]
        if category:
            query += " AND category = %s"
            params.append(category)
        query += " GROUP BY category ORDER BY category ASC"
        cur = c.execute(query, params)
        cols = [d[0] for d in cur.description]
        return [_normalize_row(dict(zip(cols, r))) for r in cur.fetchall()]

@mcp.tool()
def edit_credit(credit_id, date=None, amount=None, category=None, note=None):
    '''Edit an existing credit (income) entry by its ID. Only provided fields will be updated.'''
    fields = []
    values = []
    if date is not None:
        fields.append("date = %s")
        values.append(date)
    if amount is not None:
        fields.append("amount = %s")
        values.append(amount)
    if category is not None:
        fields.append("category = %s")
        values.append(category)
    if note is not None:
        fields.append("note = %s")
        values.append(note)
    if not fields:
        return {"status": "error", "message": "No fields to update."}
    values.append(credit_id)
    with get_connection() as c:
        c.execute(f"UPDATE credits SET {', '.join(fields)} WHERE id = %s", values)
        return {"status": "ok", "currency": "INR"}

@mcp.tool()
def list_categories():
    '''List all categories from the categories.json file.'''
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)

@mcp.resource("expense://categories", mime_type="application/json")
def categories():
    # Read fresh each time so you can edit the file without restarting
    with open(CATEGORIES_PATH, "r", encoding="utf-8") as f:
        return f.read()


@mcp.tool()
def save_salary_summary(summary_text):
    '''
    Save a custom salary summary as plain text for future reference.
    The summary_text should be a detailed description (e.g., generated by Claude or another AI).
    '''
    with get_connection() as c:
        c.execute(
            "INSERT INTO custom_salary_summaries (summary_text) VALUES (%s)",
            (summary_text,)
        )
        return {"status": "ok", "message": "Custom summary saved."}

@mcp.tool()
def list_salary_summaries():
    '''List all custom salary summaries saved as text.'''
    with get_connection() as c:
        cur = c.execute(
            """
            SELECT id, summary_text, timestamp
            FROM custom_salary_summaries
            ORDER BY timestamp DESC
            """
        )
        cols = [d[0] for d in cur.description]
        return [_normalize_row(dict(zip(cols, r))) for r in cur.fetchall()]

if __name__ == "__main__":
    mcp.run()
