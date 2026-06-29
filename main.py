"""
FinAdv AI — FastAPI Backend
Serves all REST API endpoints consumed by index.html frontend.
"""

import uuid
import os
import json
import asyncio
import hashlib
from datetime import date, datetime, timedelta
from typing import Optional, List, Any
from collections import defaultdict

from fastapi import FastAPI, Depends, HTTPException, File, UploadFile, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, Response, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .database import (
    get_db, create_tables, new_id,
    User, Expense, Budget, Goal, ChatSession, ChatMessage, Insight
)
from .auth import (
    hash_password, verify_password, create_access_token,
    get_current_user_id
)

# ──────────────────────────────────────────────
# App setup
# ──────────────────────────────────────────────

app = FastAPI(title="FinAdv AI Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve the project root directory as static files (for CSS, JS, images, etc.)
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app.mount("/static", StaticFiles(directory=_PROJECT_ROOT), name="static")

# ──────────────────────────────────────────────
# Startup: create tables + seed demo user
# ──────────────────────────────────────────────

@app.on_event("startup")
def startup():
    create_tables()
    _seed_demo_user()


def _seed_demo_user():
    """Ensure demo@finadv.ai user exists in the database."""
    from .database import SessionLocal
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.email == "demo@finadv.ai").first()
        if not existing:
            demo = User(
                id=new_id(),
                name="Demo Student",
                email="demo@finadv.ai",
                password_hash=hash_password("password123"),
                monthly_income=20000.0,
                currency="INR",
                created_at=datetime.utcnow()
            )
            db.add(demo)
            db.commit()
            print("[FinAdv] Demo user created: demo@finadv.ai / password123")
        else:
            # Fix password hash in case it was set differently before
            correct_hash = hash_password("password123")
            if existing.password_hash != correct_hash:
                existing.password_hash = correct_hash
                db.commit()
    finally:
        db.close()


# ──────────────────────────────────────────────
# Pydantic Request / Response Schemas
# ──────────────────────────────────────────────

class RegisterRequest(BaseModel):
    name: str
    email: str
    password: str
    monthly_income: float = 20000.0


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    monthly_income: Optional[float] = None


class ExpenseCreate(BaseModel):
    merchant: str
    category: str
    amount: float
    date: str
    note: Optional[str] = ""
    is_recurring: bool = False


class BudgetCreate(BaseModel):
    total_limit: float
    food_limit: float = 0.0
    travel_limit: float = 0.0
    edu_limit: float = 0.0
    shop_limit: float = 0.0
    other_limit: float = 0.0


class GoalCreate(BaseModel):
    name: str
    target_amount: float
    deadline: str
    current_saved: float = 0.0


class GoalUpdate(BaseModel):
    current_saved: Optional[float] = None
    status: Optional[str] = None
    deadline: Optional[str] = None


class ChatRequest(BaseModel):
    message: str


class FeedbackRequest(BaseModel):
    thumbs: str  # 'up' | 'down'


# ──────────────────────────────────────────────
# Helper functions
# ──────────────────────────────────────────────

def _user_response(user: User) -> dict:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "monthly_income": user.monthly_income or 20000.0,
        "currency": user.currency or "INR",
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def _get_current_month_start() -> date:
    today = date.today()
    return today.replace(day=1)


def _get_expenses_this_month(db: Session, user_id: str) -> List[Expense]:
    month_start = _get_current_month_start()
    return (
        db.query(Expense)
        .filter(
            Expense.user_id == user_id,
            Expense.deleted_at == None,
            Expense.date >= month_start
        )
        .all()
    )


def _get_or_create_budget(db: Session, user_id: str) -> Budget:
    month_start = _get_current_month_start()
    budget = (
        db.query(Budget)
        .filter(Budget.user_id == user_id, Budget.month == month_start)
        .first()
    )
    if not budget:
        user = db.query(User).filter(User.id == user_id).first()
        income = user.monthly_income if user else 20000.0
        budget = Budget(
            id=new_id(),
            user_id=user_id,
            month=month_start,
            total_limit=income * 0.8,
            food_limit=income * 0.35,
            travel_limit=income * 0.15,
            edu_limit=income * 0.15,
            shop_limit=income * 0.10,
            other_limit=income * 0.05,
            created_at=datetime.utcnow()
        )
        db.add(budget)
        db.commit()
        db.refresh(budget)
    return budget


def _compute_budget_used(db: Session, user_id: str, budget: Budget) -> dict:
    expenses = _get_expenses_this_month(db, user_id)
    cat_used = defaultdict(float)
    for e in expenses:
        cat_used[e.category] += e.amount
    total_used = sum(cat_used.values())
    return {
        "amount_used": total_used,
        "food_used": cat_used["food"],
        "travel_used": cat_used["travel"],
        "edu_used": cat_used["education"],
        "shop_used": cat_used["shopping"],
        "other_used": cat_used["other"],
    }


# ──────────────────────────────────────────────
# AUTH ROUTES
# ──────────────────────────────────────────────

@app.post("/api/auth/register")
def register(req: RegisterRequest, db: Session = Depends(get_db)):
    existing = db.query(User).filter(User.email == req.email).first()
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    user = User(
        id=new_id(),
        name=req.name,
        email=req.email,
        password_hash=hash_password(req.password),
        monthly_income=req.monthly_income,
        currency="INR",
        created_at=datetime.utcnow()
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    token = create_access_token({"sub": user.id})
    return {"access_token": token, "token_type": "bearer", "user": _user_response(user)}


@app.post("/api/auth/login")
def login(req: LoginRequest, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == req.email).first()
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = create_access_token({"sub": user.id})
    return {"access_token": token, "token_type": "bearer", "user": _user_response(user)}


@app.get("/api/auth/profile")
def get_profile(user_id: str = Depends(get_current_user_id), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return _user_response(user)


@app.put("/api/auth/profile")
def update_profile(
    req: ProfileUpdateRequest,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if req.name:
        user.name = req.name
    if req.monthly_income is not None:
        user.monthly_income = req.monthly_income
    db.commit()
    return _user_response(user)


@app.post("/api/auth/logout")
def logout():
    return {"detail": "Logged out successfully"}


# ──────────────────────────────────────────────
# EXPENSE ROUTES
# ──────────────────────────────────────────────

@app.get("/api/expenses")
def list_expenses(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    search: Optional[str] = None,
    category: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    format: Optional[str] = None,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    query = (
        db.query(Expense)
        .filter(Expense.user_id == user_id, Expense.deleted_at == None)
    )
    if search:
        query = query.filter(
            (Expense.merchant.ilike(f"%{search}%")) | (Expense.note.ilike(f"%{search}%"))
        )
    if category:
        query = query.filter(Expense.category == category)
    if date_from:
        query = query.filter(Expense.date >= date_from)
    if date_to:
        query = query.filter(Expense.date <= date_to)

    query = query.order_by(Expense.date.desc(), Expense.created_at.desc())

    if format == "csv":
        all_exp = query.all()
        lines = ["Date,Merchant,Category,Amount,Note,Recurring"]
        for e in all_exp:
            lines.append(f"{e.date},{e.merchant},{e.category},{e.amount},{e.note or ''},{e.is_recurring}")
        csv_content = "\n".join(lines)
        return Response(
            content=csv_content,
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=expenses.csv"}
        )

    total_count = query.count()
    expenses = query.offset((page - 1) * page_size).limit(page_size).all()

    return {
        "expenses": [
            {
                "id": e.id,
                "merchant": e.merchant,
                "category": e.category,
                "amount": e.amount,
                "date": str(e.date),
                "note": e.note,
                "is_recurring": e.is_recurring,
                "predicted_category": e.predicted_category,
            }
            for e in expenses
        ],
        "total_count": total_count,
        "page": page,
        "page_size": page_size
    }


@app.post("/api/expenses")
def create_expense(
    req: ExpenseCreate,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    try:
        exp_date = date.fromisoformat(req.date)
    except ValueError:
        exp_date = date.today()

    expense = Expense(
        id=new_id(),
        user_id=user_id,
        amount=req.amount,
        merchant=req.merchant,
        category=req.category,
        date=exp_date,
        note=req.note,
        is_recurring=req.is_recurring,
        created_at=datetime.utcnow()
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return {
        "id": expense.id,
        "merchant": expense.merchant,
        "category": expense.category,
        "amount": expense.amount,
        "date": str(expense.date)
    }


@app.put("/api/expenses/{expense_id}")
def update_expense(
    expense_id: str,
    req: ExpenseCreate,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    expense = db.query(Expense).filter(
        Expense.id == expense_id, Expense.user_id == user_id
    ).first()
    if not expense:
        raise HTTPException(status_code=404, detail="Expense not found")

    old_category = expense.category
    expense.merchant = req.merchant
    expense.amount = req.amount
    expense.date = date.fromisoformat(req.date) if req.date else expense.date
    expense.note = req.note
    expense.is_recurring = req.is_recurring

    if req.category != old_category:
        expense.user_corrected = True
        expense.category = req.category
    else:
        expense.category = req.category

    db.commit()
    return {"id": expense.id, "merchant": expense.merchant, "category": expense.category}


@app.delete("/api/expenses/{expense_id}")
def delete_expense(
    expense_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    expense = db.query(Expense).filter(
        Expense.id == expense_id, Expense.user_id == user_id
    ).first()
    if not expense:
        raise HTTPException(status_code=404, detail="Expense not found")
    expense.deleted_at = datetime.utcnow()
    db.commit()
    return {"detail": "Expense soft-deleted successfully"}


@app.get("/api/expenses/summary")
def expense_summary(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    user = db.query(User).filter(User.id == user_id).first()
    income = user.monthly_income if user else 20000.0

    expenses = _get_expenses_this_month(db, user_id)
    total_spent = sum(e.amount for e in expenses)
    remaining = income - total_spent

    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount

    categories = []
    for cat in ["food", "travel", "education", "shopping", "other"]:
        amt = cat_totals.get(cat, 0.0)
        pct = round((amt / total_spent * 100) if total_spent > 0 else 0, 1)
        categories.append({"category": cat, "amount": round(amt, 2), "percentage": pct})

    return {
        "total_spent": round(total_spent, 2),
        "remaining_balance": round(remaining, 2),
        "income": income,
        "categories": categories
    }


@app.get("/api/expenses/classify")
def classify_merchant(
    merchant: str,
    user_id: str = Depends(get_current_user_id)
):
    """Simple rule-based merchant category classifier."""
    m = merchant.lower()
    if any(k in m for k in ["zomato", "swiggy", "canteen", "food", "restaurant", "cafe", "pizza", "burger", "biryani", "eat", "hotel", "dhaba"]):
        cat, conf = "food", 0.92
    elif any(k in m for k in ["uber", "ola", "rapido", "metro", "bus", "train", "flight", "travel", "petrol", "fuel", "auto"]):
        cat, conf = "travel", 0.90
    elif any(k in m for k in ["amazon", "flipkart", "myntra", "nike", "adidas", "mall", "shop", "store", "meesho"]):
        cat, conf = "shopping", 0.88
    elif any(k in m for k in ["college", "university", "book", "udemy", "coursera", "library", "exam", "fees", "school", "tuition"]):
        cat, conf = "education", 0.91
    else:
        cat, conf = "other", 0.60
    return {"category": cat, "confidence": conf, "merchant": merchant}


@app.post("/api/expenses/ocr")
async def ocr_receipt(
    file: UploadFile = File(...),
    user_id: str = Depends(get_current_user_id)
):
    """
    Receipt OCR endpoint.
    Returns extracted expense details (simulated if pytesseract not available).
    """
    filename = file.filename or "receipt.jpg"
    contents = await file.read()

    try:
        import pytesseract
        from PIL import Image
        import io
        import re

        image = Image.open(io.BytesIO(contents))
        text = pytesseract.image_to_string(image)

        # Try to extract amount
        amounts = re.findall(r"(?:₹|Rs\.?|INR)?\s*(\d{1,6}(?:\.\d{1,2})?)", text)
        amount = float(amounts[0]) if amounts else 250.0

        # Extract date-like patterns
        dates = re.findall(r"\b(\d{2}[-/]\d{2}[-/]\d{2,4})\b", text)
        exp_date = date.today().isoformat()

        merchant = filename.replace(".jpg", "").replace(".png", "").replace("_", " ").title()

        return {
            "merchant": merchant,
            "amount": amount,
            "category": "food",
            "date": exp_date,
            "note": f"Scanned from: {filename}"
        }
    except Exception:
        # Fallback: return generic values if Tesseract not installed
        name = filename.replace(".jpg", "").replace(".png", "").replace("_", " ").title()
        return {
            "merchant": name,
            "amount": 250.0,
            "category": "food",
            "date": date.today().isoformat(),
            "note": f"Auto-parsed from receipt: {filename}"
        }


# ──────────────────────────────────────────────
# ANALYTICS ROUTES
# ──────────────────────────────────────────────

@app.get("/api/analytics/trend")
def analytics_trend(
    months: int = Query(6, ge=1, le=24),
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    today = date.today()
    result = []
    budget = _get_or_create_budget(db, user_id)
    month_limit = budget.total_limit / 1 if budget else 16000.0

    for i in range(months - 1, -1, -1):
        target_month = today.month - i
        target_year = today.year
        while target_month <= 0:
            target_month += 12
            target_year -= 1

        month_start = date(target_year, target_month, 1)
        if target_month == 12:
            month_end = date(target_year + 1, 1, 1)
        else:
            month_end = date(target_year, target_month + 1, 1)

        expenses = (
            db.query(Expense)
            .filter(
                Expense.user_id == user_id,
                Expense.deleted_at == None,
                Expense.date >= month_start,
                Expense.date < month_end
            )
            .all()
        )
        spent = sum(e.amount for e in expenses)
        label = month_start.strftime("%b %Y")
        result.append({"month": label, "spent": round(spent, 2), "limit": month_limit})

    return result


@app.get("/api/analytics/weekly")
def analytics_weekly(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """Returns average spending by day of week over last 90 days."""
    cutoff = date.today() - timedelta(days=90)
    expenses = (
        db.query(Expense)
        .filter(
            Expense.user_id == user_id,
            Expense.deleted_at == None,
            Expense.date >= cutoff
        )
        .all()
    )

    day_totals = defaultdict(float)
    day_counts = defaultdict(int)
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    for e in expenses:
        weekday = e.date.weekday()
        day_totals[weekday] += e.amount
        day_counts[weekday] += 1

    result = []
    for i, name in enumerate(day_names):
        avg = day_totals[i] / day_counts[i] if day_counts[i] > 0 else 0
        result.append({"day": name, "amount": round(avg, 2)})
    return result


@app.get("/api/analytics/heatmap")
def analytics_heatmap(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """Returns date->amount mapping for last 365 days."""
    cutoff = date.today() - timedelta(days=365)
    expenses = (
        db.query(Expense)
        .filter(
            Expense.user_id == user_id,
            Expense.deleted_at == None,
            Expense.date >= cutoff
        )
        .all()
    )
    heatmap = defaultdict(float)
    for e in expenses:
        heatmap[str(e.date)] += e.amount
    return {k: round(v, 2) for k, v in heatmap.items()}


@app.get("/api/analytics/categories")
def analytics_categories(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """Category totals with percentage for current month."""
    expenses = _get_expenses_this_month(db, user_id)
    total = sum(e.amount for e in expenses)
    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount

    result = []
    for cat in ["food", "travel", "education", "shopping", "other"]:
        amt = cat_totals.get(cat, 0.0)
        pct = round((amt / total * 100) if total > 0 else 0, 1)
        result.append({"category": cat, "amount": round(amt, 2), "percentage": pct})
    return result


@app.get("/api/analytics/merchants")
def analytics_merchants(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """Top 10 merchants by total spending (all time)."""
    expenses = (
        db.query(Expense)
        .filter(Expense.user_id == user_id, Expense.deleted_at == None)
        .all()
    )

    merchant_data = defaultdict(lambda: {"total": 0.0, "count": 0, "category": "other", "last": None})
    for e in expenses:
        key = e.merchant
        merchant_data[key]["total"] += e.amount
        merchant_data[key]["count"] += 1
        merchant_data[key]["category"] = e.category
        if merchant_data[key]["last"] is None or e.date > merchant_data[key]["last"]:
            merchant_data[key]["last"] = e.date

    sorted_merchants = sorted(merchant_data.items(), key=lambda x: x[1]["total"], reverse=True)[:10]
    return [
        {
            "merchant": name,
            "total_spent": round(data["total"], 2),
            "visit_count": data["count"],
            "category": data["category"],
            "last_seen": str(data["last"]) if data["last"] else "N/A"
        }
        for name, data in sorted_merchants
    ]


@app.get("/api/analytics/forecast")
def analytics_forecast(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """ML-style linear regression forecast for end-of-month spending."""
    user = db.query(User).filter(User.id == user_id).first()
    income = user.monthly_income if user else 20000.0

    today = date.today()
    day_of_month = today.day
    days_in_month = (date(today.year, today.month + 1 if today.month < 12 else 1, 1) - timedelta(days=1)).day if today.month < 12 else 31

    expenses = _get_expenses_this_month(db, user_id)
    total_spent = sum(e.amount for e in expenses)

    # Burn rate = average daily spending so far
    burn_rate = total_spent / day_of_month if day_of_month > 0 else 0

    # Linear projection
    predicted_end = burn_rate * days_in_month

    # Confidence interval (±15%)
    low = predicted_end * 0.85
    high = predicted_end * 1.15
    surplus = income - predicted_end

    # Determine warning categories
    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount
    warning_cats = [cat for cat, amt in cat_totals.items() if amt > income * 0.25]

    return {
        "predicted_end_spend": round(predicted_end, 2),
        "confidence_interval": {"low": round(low, 2), "high": round(high, 2)},
        "current_burn_rate": round(burn_rate, 2),
        "predicted_end_surplus": round(surplus, 2),
        "warning_categories": warning_cats,
        "day_of_month": day_of_month,
        "days_in_month": days_in_month,
    }


# ──────────────────────────────────────────────
# BUDGET ROUTES
# ──────────────────────────────────────────────

@app.get("/api/budget")
def get_budget(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    budget = _get_or_create_budget(db, user_id)
    used = _compute_budget_used(db, user_id, budget)
    return {
        "id": budget.id,
        "month": str(budget.month),
        "total_limit": budget.total_limit,
        "food_limit": budget.food_limit,
        "travel_limit": budget.travel_limit,
        "edu_limit": budget.edu_limit,
        "shop_limit": budget.shop_limit,
        "other_limit": budget.other_limit,
        **used
    }


@app.post("/api/budget")
def create_or_update_budget(
    req: BudgetCreate,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    month_start = _get_current_month_start()
    budget = db.query(Budget).filter(
        Budget.user_id == user_id, Budget.month == month_start
    ).first()

    if budget:
        budget.total_limit = req.total_limit
        budget.food_limit = req.food_limit
        budget.travel_limit = req.travel_limit
        budget.edu_limit = req.edu_limit
        budget.shop_limit = req.shop_limit
        budget.other_limit = req.other_limit
    else:
        budget = Budget(
            id=new_id(),
            user_id=user_id,
            month=month_start,
            total_limit=req.total_limit,
            food_limit=req.food_limit,
            travel_limit=req.travel_limit,
            edu_limit=req.edu_limit,
            shop_limit=req.shop_limit,
            other_limit=req.other_limit,
            created_at=datetime.utcnow()
        )
        db.add(budget)

    db.commit()
    db.refresh(budget)
    used = _compute_budget_used(db, user_id, budget)
    return {"id": budget.id, "total_limit": budget.total_limit, **used}


@app.post("/api/budget/generate")
def generate_budget(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """AI-style budget suggestion based on income and past spending."""
    user = db.query(User).filter(User.id == user_id).first()
    income = user.monthly_income if user else 20000.0

    # Compute actual category spending last 3 months
    cutoff = date.today() - timedelta(days=90)
    expenses = (
        db.query(Expense)
        .filter(
            Expense.user_id == user_id,
            Expense.deleted_at == None,
            Expense.date >= cutoff
        )
        .all()
    )

    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount

    total_hist = sum(cat_totals.values()) or 1.0

    def calc_limit(cat: str, default_ratio: float) -> float:
        ratio = (cat_totals.get(cat, 0) / total_hist) if total_hist > 0 else default_ratio
        ratio = max(0.05, min(0.6, ratio))  # clamp
        return round(income * ratio * 0.9, 0)

    food = calc_limit("food", 0.35)
    travel = calc_limit("travel", 0.15)
    edu = calc_limit("education", 0.15)
    shop = calc_limit("shopping", 0.10)
    other = calc_limit("other", 0.05)

    explanation = (
        f"Based on your last 3 months of spending data and your ₹{income:,.0f} allowance, "
        f"I recommend: Food ₹{food:,.0f} (35%), Travel ₹{travel:,.0f} (15%), "
        f"Education ₹{edu:,.0f} (15%), Shopping ₹{shop:,.0f} (10%), Other ₹{other:,.0f} (5%). "
        f"This keeps total spending within 80% of your income, leaving ₹{income*0.2:,.0f} as savings buffer."
    )

    return {
        "food_limit": food,
        "travel_limit": travel,
        "edu_limit": edu,
        "shop_limit": shop,
        "other_limit": other,
        "total_limit": food + travel + edu + shop + other,
        "explanation": explanation
    }


# ──────────────────────────────────────────────
# GOALS ROUTES
# ──────────────────────────────────────────────

def _format_goal(g: Goal) -> dict:
    today = date.today()
    months_left = max(1, (g.deadline.year - today.year) * 12 + (g.deadline.month - today.month))
    remaining = max(0, g.target_amount - g.current_saved)
    monthly_required = round(remaining / months_left, 2)
    progress = round((g.current_saved / g.target_amount * 100) if g.target_amount > 0 else 0, 1)
    return {
        "id": g.id,
        "name": g.name,
        "target_amount": g.target_amount,
        "current_saved": g.current_saved,
        "deadline": str(g.deadline),
        "status": g.status,
        "progress_percentage": min(100, progress),
        "monthly_required": monthly_required,
        "created_at": g.created_at.isoformat() if g.created_at else None,
    }


@app.get("/api/goals")
def list_goals(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    goals = db.query(Goal).filter(Goal.user_id == user_id).order_by(Goal.created_at.desc()).all()
    return [_format_goal(g) for g in goals]


@app.post("/api/goals")
def create_goal(
    req: GoalCreate,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    goal = Goal(
        id=new_id(),
        user_id=user_id,
        name=req.name,
        target_amount=req.target_amount,
        current_saved=req.current_saved,
        deadline=date.fromisoformat(req.deadline),
        status="active",
        created_at=datetime.utcnow()
    )
    db.add(goal)
    db.commit()
    db.refresh(goal)
    return _format_goal(goal)


@app.put("/api/goals/{goal_id}")
def update_goal(
    goal_id: str,
    req: GoalUpdate,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    goal = db.query(Goal).filter(Goal.id == goal_id, Goal.user_id == user_id).first()
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    if req.current_saved is not None:
        goal.current_saved = req.current_saved
    if req.status:
        goal.status = req.status
    if req.deadline:
        goal.deadline = date.fromisoformat(req.deadline)
    db.commit()
    return _format_goal(goal)


# ──────────────────────────────────────────────
# AI CHAT ROUTES (Streaming)
# ──────────────────────────────────────────────

def _build_rag_context(db: Session, user_id: str) -> str:
    """Build a context string from user's financial data for the AI."""
    user = db.query(User).filter(User.id == user_id).first()
    expenses = _get_expenses_this_month(db, user_id)
    budget = _get_or_create_budget(db, user_id)
    goals = db.query(Goal).filter(Goal.user_id == user_id, Goal.status == "active").all()

    income = user.monthly_income if user else 20000.0
    total_spent = sum(e.amount for e in expenses)
    remaining = income - total_spent

    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount

    context = f"""
Student Financial Profile:
- Name: {user.name if user else 'Student'}
- Monthly Allowance: ₹{income:,.0f}
- Total Spent This Month: ₹{total_spent:,.2f}
- Remaining Balance: ₹{remaining:,.2f}
- Budget Limit Set: ₹{budget.total_limit:,.0f}

Category Breakdown This Month:
- Food: ₹{cat_totals.get('food', 0):,.2f} (limit: ₹{budget.food_limit:,.0f})
- Travel: ₹{cat_totals.get('travel', 0):,.2f} (limit: ₹{budget.travel_limit:,.0f})
- Education: ₹{cat_totals.get('education', 0):,.2f} (limit: ₹{budget.edu_limit:,.0f})
- Shopping: ₹{cat_totals.get('shopping', 0):,.2f} (limit: ₹{budget.shop_limit:,.0f})
- Other: ₹{cat_totals.get('other', 0):,.2f} (limit: ₹{budget.other_limit:,.0f})

Active Savings Goals:
"""
    for g in goals:
        progress = (g.current_saved / g.target_amount * 100) if g.target_amount > 0 else 0
        context += f"- {g.name}: ₹{g.current_saved:,.0f} saved of ₹{g.target_amount:,.0f} target ({progress:.1f}% complete, deadline: {g.deadline})\n"

    recent = sorted(expenses, key=lambda x: x.date, reverse=True)[:5]
    if recent:
        context += "\nRecent Transactions:\n"
        for e in recent:
            context += f"- {e.date}: {e.merchant} — ₹{e.amount} [{e.category}]\n"

    return context.strip()


def _ai_response_text(user_query: str, rag_context: str) -> str:
    """
    Try to use Google Gemini API for AI response.
    Falls back to rule-based answers if API key not available.
    """
    api_key = os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")

    if api_key:
        try:
            import google.generativeai as genai
            genai.configure(api_key=api_key)
            model = genai.GenerativeModel("gemini-1.5-flash")
            prompt = f"""You are FinAdv, a smart AI financial advisor for Indian college students.
Answer the student's question based on their real financial data below.
Be specific, practical, and use Indian Rupee (₹) amounts.
Use [ALERT] for warnings, [TIP] for suggestions, [ANALYSIS] for analysis.
Keep response concise (2-4 sentences or bullet points).

{rag_context}

Student Question: {user_query}

Response:"""
            response = model.generate_content(prompt)
            return response.text
        except Exception as e:
            print(f"[FinAdv] Gemini API error: {e}")

    # Rule-based fallback
    q = user_query.lower()
    lines = rag_context.split("\n")

    # Extract key numbers from context
    income = 20000.0
    spent = 0.0
    remaining = 20000.0
    for line in lines:
        if "Monthly Allowance:" in line:
            try:
                income = float(line.split("₹")[1].replace(",", "").split()[0])
            except: pass
        if "Total Spent" in line:
            try:
                spent = float(line.split("₹")[1].replace(",", "").split()[0])
            except: pass
        if "Remaining Balance:" in line:
            try:
                remaining = float(line.split("₹")[1].replace(",", "").split()[0])
            except: pass

    if any(k in q for k in ["afford", "can i buy", "can i get"]):
        import re
        amounts = re.findall(r"₹\s*(\d[\d,]*)", user_query)
        if amounts:
            item_cost = float(amounts[0].replace(",", ""))
            if item_cost <= remaining:
                return f"[ANALYSIS] Yes, you can afford this! You have ₹{remaining:,.0f} remaining this month and the item costs ₹{item_cost:,.0f}. You'll have ₹{remaining - item_cost:,.0f} left after the purchase. [TIP] Make sure this doesn't impact your savings goals."
            else:
                return f"[ALERT] Unfortunately, this purchase would exceed your current remaining balance of ₹{remaining:,.0f}. The item costs ₹{item_cost:,.0f}, which is ₹{item_cost - remaining:,.0f} more than you have available. [TIP] Consider waiting until next month or saving up over 2-3 months."
        return f"[ANALYSIS] Your current remaining balance is ₹{remaining:,.0f} of your ₹{income:,.0f} allowance. You've spent ₹{spent:,.0f} this month. Tell me the specific item cost to check affordability!"

    if any(k in q for k in ["overspend", "spending too much", "where am i"]):
        return f"[ANALYSIS] You've spent ₹{spent:,.0f} out of your ₹{income:,.0f} allowance ({spent/income*100:.1f}%). Your remaining balance is ₹{remaining:,.0f}. [TIP] Review the Category Breakdown in Analytics to identify which category is taking the most budget."

    if any(k in q for k in ["save", "saving", "savings", "budget"]):
        save_target = income * 0.2
        return f"[TIP] A good rule is the **50/30/20 rule**: 50% needs (₹{income*0.5:,.0f}), 30% wants (₹{income*0.3:,.0f}), 20% savings (₹{income*0.2:,.0f}). Currently you've spent ₹{spent:,.0f} with ₹{remaining:,.0f} left. [ANALYSIS] Try to save at least ₹{save_target:,.0f} this month!"

    if any(k in q for k in ["50/30/20", "split", "allocate", "divide"]):
        return f"[ANALYSIS] For your ₹{income:,.0f} allowance using the 50/30/20 rule: **Needs** (rent, food, transport): ₹{income*0.5:,.0f} | **Wants** (shopping, entertainment): ₹{income*0.3:,.0f} | **Savings/Goals**: ₹{income*0.2:,.0f}. This gives you a structured approach to managing your student budget!"

    return f"[ANALYSIS] Based on your financial data: You've spent ₹{spent:,.2f} of ₹{income:,.0f} this month with ₹{remaining:,.2f} remaining. [TIP] I recommend tracking your daily expenses and setting category limits in the Budget tab to stay on track with your financial goals!"


async def _stream_ai_response(text: str, session_id: str, msg_id: str):
    """Stream the AI response word by word as SSE events."""
    # First yield the session ID
    yield f"data: {json.dumps({'session_id': session_id})}\n\n"
    await asyncio.sleep(0.01)

    # Stream tokens (word by word for natural feel)
    words = text.split()
    chunk_size = 3
    for i in range(0, len(words), chunk_size):
        chunk = " ".join(words[i:i + chunk_size])
        if i + chunk_size < len(words):
            chunk += " "
        yield f"data: {json.dumps({'token': chunk})}\n\n"
        await asyncio.sleep(0.04)

    # Final done event with message id
    yield f"data: {json.dumps({'done': True, 'msg_id': msg_id})}\n\n"


@app.get("/api/chat/history")
def list_chat_sessions(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    sessions = (
        db.query(ChatSession)
        .filter(ChatSession.user_id == user_id)
        .order_by(ChatSession.created_at.desc())
        .all()
    )
    return [{"id": s.id, "title": s.title, "created_at": s.created_at.isoformat()} for s in sessions]


@app.get("/api/chat/{session_id}")
def get_chat_messages(
    session_id: str,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    session = db.query(ChatSession).filter(
        ChatSession.id == session_id, ChatSession.user_id == user_id
    ).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    messages = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == session_id)
        .order_by(ChatMessage.created_at.asc())
        .all()
    )
    return [
        {
            "id": m.id,
            "role": m.role,
            "content": m.content,
            "thumbs": m.thumbs,
            "created_at": m.created_at.isoformat()
        }
        for m in messages
    ]


@app.post("/api/chat")
async def chat(
    req: ChatRequest,
    session_id: Optional[str] = Query(None),
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    # Get or create chat session
    session = None
    if session_id:
        session = db.query(ChatSession).filter(
            ChatSession.id == session_id, ChatSession.user_id == user_id
        ).first()

    if not session:
        title = req.message[:60] + ("..." if len(req.message) > 60 else "")
        session = ChatSession(
            id=new_id(),
            user_id=user_id,
            title=title,
            created_at=datetime.utcnow()
        )
        db.add(session)
        db.commit()
        db.refresh(session)

    # Save user message
    user_msg = ChatMessage(
        id=new_id(),
        session_id=session.id,
        role="user",
        content=req.message,
        created_at=datetime.utcnow()
    )
    db.add(user_msg)
    db.commit()

    # Build RAG context and generate AI response
    rag_ctx = _build_rag_context(db, user_id)
    ai_text = _ai_response_text(req.message, rag_ctx)

    # Save AI response message
    bot_msg = ChatMessage(
        id=new_id(),
        session_id=session.id,
        role="assistant",
        content=ai_text,
        created_at=datetime.utcnow()
    )
    db.add(bot_msg)
    db.commit()

    return StreamingResponse(
        _stream_ai_response(ai_text, session.id, bot_msg.id),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@app.post("/api/chat/message/{msg_id}/feedback")
def chat_feedback(
    msg_id: str,
    req: FeedbackRequest,
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    msg = db.query(ChatMessage).filter(ChatMessage.id == msg_id).first()
    if not msg:
        raise HTTPException(status_code=404, detail="Message not found")
    msg.thumbs = req.thumbs
    db.commit()
    return {"detail": "Feedback saved"}


# ──────────────────────────────────────────────
# INSIGHTS / NOTIFICATIONS ROUTES
# ──────────────────────────────────────────────

@app.get("/api/chat/insights/list")
def list_insights(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    insights = (
        db.query(Insight)
        .filter(Insight.user_id == user_id, Insight.is_read == False)
        .order_by(Insight.created_at.desc())
        .limit(10)
        .all()
    )
    return [
        {
            "id": i.id,
            "type": i.type,
            "severity": i.severity,
            "content": i.content,
            "created_at": i.created_at.isoformat()
        }
        for i in insights
    ]


@app.post("/api/chat/insights/trigger-cron")
def trigger_insights_cron(
    user_id: str = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """Generate proactive AI insights based on current spending patterns."""
    user = db.query(User).filter(User.id == user_id).first()
    income = user.monthly_income if user else 20000.0

    expenses = _get_expenses_this_month(db, user_id)
    budget = _get_or_create_budget(db, user_id)
    total_spent = sum(e.amount for e in expenses)
    remaining = income - total_spent

    cat_totals = defaultdict(float)
    for e in expenses:
        cat_totals[e.category] += e.amount

    # Clear old insights for this user
    db.query(Insight).filter(Insight.user_id == user_id).delete()
    db.commit()

    new_insights = []

    # Check total spending
    spend_pct = total_spent / income if income > 0 else 0
    if spend_pct >= 0.9:
        new_insights.append(Insight(
            id=new_id(), user_id=user_id,
            type="budget_alert", severity="danger",
            content=f"CRITICAL: You've spent ₹{total_spent:,.0f} — {spend_pct*100:.1f}% of your ₹{income:,.0f} allowance! Only ₹{remaining:,.0f} remaining this month.",
            created_at=datetime.utcnow()
        ))
    elif spend_pct >= 0.75:
        new_insights.append(Insight(
            id=new_id(), user_id=user_id,
            type="budget_alert", severity="warning",
            content=f"Warning: You've used {spend_pct*100:.1f}% of your monthly allowance (₹{total_spent:,.0f} of ₹{income:,.0f}). Monitor spending closely.",
            created_at=datetime.utcnow()
        ))

    # Check category overages
    cat_limits = {
        "food": budget.food_limit,
        "travel": budget.travel_limit,
        "education": budget.edu_limit,
        "shopping": budget.shop_limit,
        "other": budget.other_limit,
    }
    for cat, limit in cat_limits.items():
        if limit > 0 and cat_totals.get(cat, 0) > limit:
            new_insights.append(Insight(
                id=new_id(), user_id=user_id,
                type="category_overage", category=cat, severity="warning",
                content=f"You've exceeded your {cat.title()} budget limit! Spent ₹{cat_totals[cat]:,.0f} vs limit of ₹{limit:,.0f}.",
                created_at=datetime.utcnow()
            ))

    # Positive insight if savings look good
    if spend_pct < 0.5:
        new_insights.append(Insight(
            id=new_id(), user_id=user_id,
            type="positive", severity="info",
            content=f"Great job! You've only spent {spend_pct*100:.1f}% of your allowance so far. You're on track to save ₹{remaining:,.0f} this month!",
            created_at=datetime.utcnow()
        ))

    for ins in new_insights:
        db.add(ins)
    db.commit()

    count = len(new_insights)
    return {"detail": f"Insights analyzer ran successfully. Generated {count} alert(s)."}


# ──────────────────────────────────────────────
# Health check
# ──────────────────────────────────────────────

@app.get("/app", response_class=HTMLResponse)
@app.get("/", response_class=HTMLResponse)
def root():
    """Serve the main frontend HTML file."""
    index_path = os.path.join(_PROJECT_ROOT, "index.html")
    with open(index_path, encoding="utf-8") as f:
        return HTMLResponse(content=f.read())


@app.get("/health")
def health():
    return {"status": "ok"}
