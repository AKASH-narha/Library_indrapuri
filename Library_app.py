import os
import sqlite3
import datetime
from typing import Optional, Tuple, List

import streamlit as st
import pandas as pd

# -------------------- Optional Twilio (safe import) --------------------
TWILIO_AVAILABLE = True
try:
    from twilio.rest import Client  # type: ignore
except Exception:
    TWILIO_AVAILABLE = False
    Client = None  # type: ignore


# -------------------- Helpers --------------------
@st.cache_resource(show_spinner=False)
def get_db():
    conn = sqlite3.connect("library.db", check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db():
    conn = get_db()
    cur = conn.cursor()
    # Users table
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            library_code   TEXT PRIMARY KEY,
            name           TEXT NOT NULL,
            email          TEXT,
            contact        TEXT,             -- include +country code, e.g., +91XXXXXXXXXX
            seatno         TEXT,
            created_at     TEXT NOT NULL
        )
    """)
    # Payments per month (YYYY-MM)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            library_code   TEXT NOT NULL,
            month          TEXT NOT NULL,    -- format YYYY-MM
            amount         REAL,
            paid           INTEGER NOT NULL DEFAULT 0,
            paid_at        TEXT,
            UNIQUE(library_code, month),
            FOREIGN KEY(library_code) REFERENCES users(library_code) ON DELETE CASCADE
        )
    """)
    # Simple message log (works even if Twilio is disabled)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS message_log (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            library_code   TEXT,
            month          TEXT,
            phone          TEXT,
            channel        TEXT,
            message        TEXT,
            status         TEXT,
            created_at     TEXT
        )
    """)
    conn.commit()

def month_key(dt: Optional[datetime.datetime] = None) -> str:
    if dt is None:
        dt = datetime.datetime.now()
    return dt.strftime("%Y-%m")

def get_twilio_credentials() -> Optional[Tuple[str, str, str]]:
    """Return (SID, TOKEN, FROM_PHONE) if available from st.secrets or env vars."""
    sid = token = from_phone = None
    # Try Streamlit secrets first
    try:
        sid = st.secrets.get("TWILIO_SID", None)
        token = st.secrets.get("TWILIO_TOKEN", None)
        from_phone = st.secrets.get("TWILIO_PHONE", None)
    except Exception:
        pass
    # Fallback to env vars
    sid = sid or os.getenv("TWILIO_SID")
    token = token or os.getenv("TWILIO_TOKEN")
    from_phone = from_phone or os.getenv("TWILIO_PHONE")
    if sid and token and from_phone:
        return sid, token, from_phone
    return None

def send_message(phone: str, message: str, channel: str, library_code: str, month: str):
    """Send SMS via Twilio if configured, else log locally and show info."""
    ts = datetime.datetime.now().isoformat(timespec="seconds")
    conn = get_db()
    cur = conn.cursor()

    creds = get_twilio_credentials()
    if TWILIO_AVAILABLE and creds:
        sid, token, from_phone = creds
        try:
            client = Client(sid, token)
            # For WhatsApp via Twilio, you must use the 'whatsapp:' prefix and a WhatsApp-enabled from_ number.
            if channel.lower() == "whatsapp":
                to = f"whatsapp:{phone}"
                frm = f"whatsapp:{from_phone}"
            else:
                to = phone
                frm = from_phone

            client.messages.create(body=message, from_=frm, to=to)
            status = "SENT"
            st.success(f"📩 Sent {channel} to {phone}")
        except Exception as e:
            status = f"ERROR: {e}"
            st.error(f"❌ Could not send via Twilio: {e}")
    else:
        # Fallback: log + show copyable message
        status = "LOGGED_ONLY"
        st.info("Twilio not configured. Message was logged below. Copy & send manually:")
        st.code(message)

    cur.execute("""
        INSERT INTO message_log (library_code, month, phone, channel, message, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (library_code, month, phone, channel.upper(), message, status, ts))
    conn.commit()


# -------------------- Data access --------------------
def create_user(code: str, name: str, email: str, contact: str, seatno: str) -> bool:
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO users (library_code, name, email, contact, seatno, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (code.strip(), name.strip(), email.strip(), contact.strip(), seatno.strip(),
              datetime.datetime.now().isoformat(timespec="seconds")))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False

def get_user(code: str) -> Optional[sqlite3.Row]:
    conn = get_db()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE library_code = ?", (code.strip(),))
    return cur.fetchone()

def ensure_payment_row(code: str, yyyymm: str):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        INSERT OR IGNORE INTO payments (library_code, month, amount, paid, paid_at)
        VALUES (?, ?, NULL, 0, NULL)
    """, (code, yyyymm))
    conn.commit()

def get_payment_status(code: str, yyyymm: str) -> Tuple[bool, Optional[float], Optional[str]]:
    ensure_payment_row(code, yyyymm)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT paid, amount, paid_at FROM payments
        WHERE library_code = ? AND month = ?
    """, (code, yyyymm))
    row = cur.fetchone()
    if not row:
        return (False, None, None)
    paid_bool = bool(row[0])
    return (paid_bool, row[1], row[2])

def set_payment_status(code: str, yyyymm: str, paid: bool, amount: Optional[float]):
    ensure_payment_row(code, yyyymm)
    conn = get_db()
    cur = conn.cursor()
    if paid:
        cur.execute("""
            UPDATE payments
               SET paid = 1, amount = ?, paid_at = ?
             WHERE library_code = ? AND month = ?
        """, (amount, datetime.datetime.now().isoformat(timespec="seconds"), code, yyyymm))
    else:
        cur.execute("""
            UPDATE payments
               SET paid = 0, amount = ?, paid_at = NULL
             WHERE library_code = ? AND month = ?
        """, (amount, code, yyyymm))
    conn.commit()

def list_unpaid_users(yyyymm: str) -> List[sqlite3.Row]:
    conn = get_db()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("""
        SELECT u.library_code, u.name, u.email, u.contact, u.seatno
          FROM users u
     LEFT JOIN payments p
            ON p.library_code = u.library_code
           AND p.month = ?
         WHERE COALESCE(p.paid, 0) = 0
         ORDER BY u.library_code
    """, (yyyymm,))
    return cur.fetchall()

def list_all_users() -> pd.DataFrame:
    conn = get_db()
    df = pd.read_sql_query("SELECT library_code, name, email, contact, seatno, created_at FROM users ORDER BY library_code", conn)
    return df


# -------------------- UI --------------------
st.set_page_config(page_title="Library Management", page_icon="📚", layout="centered")
init_db()

st.title("📚 Library Management System")

with st.sidebar:
    st.header("Navigation")
    page = st.radio("Go to", ["Create Account", "Login", "Admin"])
    st.caption("Tip: Add your Twilio creds via *Secrets* or *env vars* to enable real SMS/WhatsApp.")

# ------------- Create Account -------------
if page == "Create Account":
    st.subheader("🆕 Create New Account")
    col1, col2 = st.columns(2)
    with col1:
        name = st.text_input("Name *")
        email = st.text_input("Email")
        seatno = st.text_input("Seat No")
    with col2:
        contact = st.text_input("Contact (e.g., +91XXXXXXXXXX)")
        library_code = st.text_input("Library Code (Unique) *")

    if st.button("Create Account", type="primary"):
        if not name.strip() or not library_code.strip():
            st.warning("Please fill required fields marked with *.")
        else:
            ok = create_user(library_code, name, email, contact, seatno)
            if ok:
                st.success(f"✅ Account created! Library Code: *{library_code}*")
            else:
                st.error("❌ Library Code already exists. Try another.")

# ------------- Login -------------
elif page == "Login":
    st.subheader("🔑 Login with Library Code")
    code = st.text_input("Enter your Library Code")
    current_month = month_key()

    if st.button("Login", type="primary"):
        user = get_user(code)
        if not user:
            st.error("❌ Invalid Library Code.")
        else:
            st.success(f"👋 Welcome, {user['name']} ({user['library_code']})")
            st.write(f"📧 Email: {user['email'] or '—'}")
            st.write(f"📞 Contact: {user['contact'] or '—'}")
            st.write(f"💺 Seat: {user['seatno'] or '—'}")

            paid, amount, paid_at = get_payment_status(user["library_code"], current_month)
            st.markdown("### 📅 Current Month Status")
            st.write(f"Month: *{current_month}*")
            st.write(f"Fee Paid: {'✅ Yes' if paid else '❌ No'}")
            st.write(f"Amount: {amount if amount is not None else '—'}")
            st.write(f"Paid At: {paid_at or '—'}")

            st.divider()
            st.markdown("#### Update This Month")
            colA, colB = st.columns(2)
            with colA:
                new_amount = st.number_input("Amount (₹)", min_value=0.0, step=50.0, value=float(amount) if amount else 0.0)
            with colB:
                action = st.radio("Set Status", ["Mark as PAID", "Mark as NOT PAID"])

            if st.button("Save Status"):
                set_payment_status(user["library_code"], current_month, paid=(action == "Mark as PAID"), amount=new_amount)
                st.success("✅ Updated. Re-login to refresh, or change page to reload.")

            st.divider()
            st.markdown("#### Send Monthly Reminder")
            reminder_paid = f"Hello {user['name']}, your library fee for {current_month} is already PAID. ✅ Thank you!"
            reminder_due = f"Hello {user['name']}, your library fee for {current_month} is DUE. Please pay at the counter. Thank you."

            message = reminder_paid if paid else reminder_due
            st.code(message)

            channel = st.selectbox("Channel", ["SMS", "WhatsApp"])
            if st.button("📩 Send Reminder"):
                phone = (user["contact"] or "").strip()
                if not phone:
                    st.error("No phone number saved for this user.")
                else:
                    # Twilio requires +country code format
                    if not phone.startswith("+"):
                        st.warning("Phone should include country code, e.g., +91XXXXXXXXXX")
                    send_message(phone, message, channel, user["library_code"], current_month)

# ------------- Admin -------------
else:
    st.subheader("🛠 Admin Panel")
    cm = st.text_input("Month (YYYY-MM)", value=month_key())
    st.caption("Example: 2025-08")

    tabs = st.tabs(["Unpaid List", "All Users", "Bulk Reminders", "Message Log"])

    # Unpaid users
    with tabs[0]:
        rows = list_unpaid_users(cm)
        if not rows:
            st.success("🎉 Everyone is paid for this month!")
        else:
            df = pd.DataFrame(rows, columns=["library_code", "name", "email", "contact", "seatno"])
            st.dataframe(df, use_container_width=True)
            csv = df.to_csv(index=False).encode("utf-8")
            st.download_button("⬇ Download Unpaid CSV", data=csv, file_name=f"unpaid_{cm}.csv", mime="text/csv")

    # All users
    with tabs[1]:
        df_all = list_all_users()
        st.dataframe(df_all, use_container_width=True)
        csv_all = df_all.to_csv(index=False).encode("utf-8")
        st.download_button("⬇ Download All Users", data=csv_all, file_name="users.csv", mime="text/csv")

    # Bulk reminders
    with tabs[2]:
        rows = list_unpaid_users(cm)
        st.write(f"Unpaid count for *{cm}: **{len(rows)}*")
        bulk_channel = st.selectbox("Channel for bulk", ["SMS", "WhatsApp"])
        template = st.text_area(
            "Message template",
            value=f"Hello {{name}}, your library fee for {cm} is DUE. Please pay at the counter."
        )
        if st.button("📣 Send Bulk Reminders"):
            if not rows:
                st.info("No unpaid users.")
            else:
                sent = 0
                for r in rows:
                    phone = (r["contact"] or "").strip()
                    if not phone:
                        continue
                    msg = template.replace("{name}", r["name"]).replace("{code}", r["library_code"])
                    send_message(phone, msg, bulk_channel, r["library_code"], cm)
                    sent += 1
                st.success(f"✅ Attempted to send {sent} reminder(s).")

    # Message log
    with tabs[3]:
        conn = get_db()
        log_df = pd.read_sql_query(
            "SELECT created_at, library_code, month, phone, channel, status, message FROM message_log ORDER BY id DESC LIMIT 500",
            conn
        )
        st.dataframe(log_df, use_container_width=True)
