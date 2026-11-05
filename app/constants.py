"""Single source of truth for categories, statuses and Teller mappings."""

# ---- Categories -------------------------------------------------------------
CATEGORIES = (
    "Groceries",
    "Gas & Auto",
    "Eating Out",
    "Bills & Subscriptions",
    "Shopping & Personal",
    "Business",
    "Health",
    "Fees & Interest",
    "Rent",
    "Insurance",
    "Debt Payment",
    "Transfer",
    "Income",
    "Side Income",
    "Other",
)
FEES = "Fees & Interest"
TRANSFER = "Transfer"
DEBT_PAYMENT = "Debt Payment"
OTHER = "Other"

# Covered by paycheck set-asides, or not spending at all.
EXCLUDED_FROM_SPENDING = frozenset(
    {"Rent", "Insurance", "Debt Payment", "Transfer", "Income", "Side Income"}
)

CATEGORY_SOURCES = ("auto", "rule", "manual")
TXN_STATUSES = ("pending", "posted")

ACCOUNT_ROLES = ("checking", "savings", "emergency_fund", "card", "ignore")

# Non-personal default merchant rules seeded by init-db. The checking-side outflow of a
# card payment is Debt Payment so the payment is not counted twice (card side = Transfer).
DEFAULT_MERCHANT_RULES = (
    ("card payment", DEBT_PAYMENT),
    ("credit crd", DEBT_PAYMENT),
    ("crcardpmt", DEBT_PAYMENT),
    ("epay", DEBT_PAYMENT),
    ("interest charge", FEES),
    ("late fee", FEES),
    ("overdraft", FEES),
    ("monthly service fee", FEES),
)

# ---- Bank data providers ------------------------------------------------------
BANK_PROVIDERS = ("plaid", "teller")

# ---- Plaid (verified against plaid.com/docs on 2026-11-05) ---------------------
# Auth: client_id + secret in the JSON body. Amounts: positive = money OUT of the account
# (documented), so every amount is negated to our convention (negative = money leaving).
PLAID_HOSTS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
PLAID_LINK_SCRIPT = "https://cdn.plaid.com/link/v2/stable/link-initialize.js"
PLAID_CDN_ORIGIN = "https://cdn.plaid.com/"
PLAID_PRODUCTS = ("transactions",)
PLAID_OPTIONAL_PRODUCTS = ("liabilities",)  # card APR / minimum / due date when the bank supports it
PLAID_DAYS_REQUESTED = 730
PLAID_SYNC_PAGE = 500
PLAID_RECONNECT_CODES = frozenset({"ITEM_LOGIN_REQUIRED", "ITEM_LOCKED", "USER_PERMISSION_REVOKED",
                                   "ACCESS_NOT_GRANTED", "INVALID_ACCESS_TOKEN"})
PLAID_NOT_READY_CODES = frozenset({"PRODUCT_NOT_READY"})
PLAID_RESTART_CODES = frozenset({"TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION"})
# personal_finance_category (PFCv2) -> our category. Detailed codes win over primary codes.
PLAID_DETAILED_MAP = {
    "FOOD_AND_DRINK_GROCERIES": "Groceries",
    "GENERAL_SERVICES_AUTOMOTIVE": "Gas & Auto",
    "GENERAL_SERVICES_INSURANCE": "Insurance",
    "RENT_AND_UTILITIES_RENT": "Rent",
    "INCOME_GIG_ECONOMY": "Side Income",
    "INCOME_CONTRACTOR": "Side Income",
}
PLAID_PRIMARY_MAP = {
    "FOOD_AND_DRINK": "Eating Out",
    "TRANSPORTATION": "Gas & Auto",
    "GENERAL_MERCHANDISE": "Shopping & Personal",
    "HOME_IMPROVEMENT": "Shopping & Personal",
    "PERSONAL_CARE": "Shopping & Personal",
    "ENTERTAINMENT": "Shopping & Personal",
    "GENERAL_SERVICES": "Bills & Subscriptions",
    "RENT_AND_UTILITIES": "Bills & Subscriptions",
    "MEDICAL": "Health",
    "BANK_FEES": "Fees & Interest",
    "LOAN_PAYMENTS": "Debt Payment",
    "LOAN_DISBURSEMENTS": "Transfer",
    "TRANSFER_IN": "Transfer",
    "TRANSFER_OUT": "Transfer",
    "INCOME": "Income",
}
# On a card account, an inflow in these Plaid categories is a payment to the card (Transfer).
PLAID_CARD_PAYMENT_PREFIXES = ("LOAN_PAYMENTS", "TRANSFER_IN")

# ---- Teller ----------------------------------------------------------------
# Verified against teller.io/docs on 2026-11-03: Basic auth (token as username, empty
# password) + mTLS client cert outside sandbox; /accounts, /accounts/{id}/balances,
# /accounts/{id}/transactions?count=N; disconnected enrollments -> 404 with code
# "enrollment.disconnected*"; 403 = invalid/revoked token; 410 = account gone (closed).
TELLER_API_BASE = "https://api.teller.io"
TELLER_CONNECT_SCRIPT = "https://cdn.teller.io/connect/connect.js"
TELLER_CONNECT_SCRIPT_ORIGINS = ("https://cdn.teller.io",)
# Frame/API origins Connect uses aren't documented; these cover teller.io and its subdomains.
# If Connect is blocked, the browser console names the missing origin (one-time go-live check).
TELLER_CONNECT_FRAME_ORIGINS = ("https://teller.io", "https://*.teller.io")
TELLER_CONNECT_API_ORIGINS = ("https://api.teller.io", "https://*.teller.io")
TELLER_TXN_COUNT = 250  # recent window per sync
TELLER_DISCONNECT_CODE_PREFIXES = ("enrollment.disconnected",)
TELLER_RECONNECT_HTTP = (403,)  # invalid or revoked access token -> needs Connect again
TELLER_ACCOUNT_GONE_HTTP = (410,)

# Teller details.category -> our category. Anything else -> Other. Teller's documented values:
# accommodation advertising bar charity clothing dining education electronics entertainment fuel
# general groceries health home income insurance investment loan office phone service shopping
# software sport tax transport transportation utilities
TELLER_CATEGORY_MAP = {
    "groceries": "Groceries",
    "fuel": "Gas & Auto",
    "transport": "Gas & Auto",
    "transportation": "Gas & Auto",
    "dining": "Eating Out",
    "bar": "Eating Out",
    "utilities": "Bills & Subscriptions",
    "phone": "Bills & Subscriptions",
    "service": "Bills & Subscriptions",
    "software": "Bills & Subscriptions",
    "shopping": "Shopping & Personal",
    "clothing": "Shopping & Personal",
    "electronics": "Shopping & Personal",
    "home": "Shopping & Personal",
    "general": "Shopping & Personal",
    "health": "Health",
    "insurance": "Insurance",
    "income": "Income",
    "loan": "Debt Payment",
    "advertising": "Business",
    "office": "Business",
}

# ---- Tasks ------------------------------------------------------------------
TASK_STATUSES = ("inbox", "next", "doing", "waiting", "done")
TASK_RECUR = ("daily", "weekdays", "weekly", "monthly")
TASK_SOURCES = ("manual", "bill", "notion")
TODAY_LIMIT = 12
DEFAULT_PRIORITY = 4

# Non-personal seed areas (name, tier). Editable in Settings.
SEED_AREAS = (
    ("Money", 1),
    ("Static Designs", 2),
    ("Reselling", 2),
    ("PixelFlip", 2),
    ("Gameboy Retreat", 2),
    ("Vehicles", 3),
    ("Piston Alley", 4),
    ("Personal", 3),
)
MONEY_AREA = "Money"

# ---- Budget -----------------------------------------------------------------
ALLOCATION_KEYS = (
    ("rent", "Rent set-aside"),
    ("insurance", "Insurance set-aside"),
    ("debt", "To debt"),
    ("emergency_fund", "To emergency fund"),
    ("upcoming", "To upcoming costs"),
)
PAY_PERIOD_DAYS = 14

# ---- Gmail brief ------------------------------------------------------------
GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
GMAIL_OAUTH_PORT = 8765
GMAIL_KEEP_DAYS = 14
BRIEF_KEEP_DAYS = 30
BUCKETS = ("money", "business", "deadlines", "needs_reply", "other")
GMAIL_CATEGORY_LABELS = {
    "CATEGORY_PROMOTIONS": "Promotions",
    "CATEGORY_SOCIAL": "Social",
    "CATEGORY_UPDATES": "Updates",
    "CATEGORY_FORUMS": "Forums",
    "CATEGORY_PERSONAL": "Primary",
}
DEFAULT_BRIEF_RULES = {
    "money_domains": ["wellsfargo.com", "capitalone.com", "chase.com", "bmo.com", "creditkarma.com"],
    "money_keywords": ["payment", "statement", "past due", "bill", "autopay"],
    "business_domains": [],
    "business_keywords": ["invoice", "quote", "website", "lead", "order"],
    "deadline_keywords": ["due", "deadline", "expires", "appointment", "reminder"],
    "noreply_patterns": ["noreply", "no-reply", "notifications"],
}

# ---- Auth -------------------------------------------------------------------
LOCKOUT_MAX_FAILURES = 5
LOCKOUT_WINDOW_MINUTES = 15
LOGIN_ATTEMPT_KEEP_DAYS = 30
SESSION_COOKIE_NAME = "__Host-cc"
AUTH_ALLOWLIST = frozenset({"auth.login", "static"})
JSON_AUTH_ENDPOINTS = frozenset({"finance.connect_complete"})

BACKUP_KEEP = 14
