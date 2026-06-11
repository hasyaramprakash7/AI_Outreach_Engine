#!/usr/bin/env python3
"""
Multi‑Mailbox AI Outreach Engine – Ultimate Production Version (Fixed Throttle)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
• Automatic daily counter reset (no more Excel editing)
• Multi‑threaded parallel sending (configurable workers)
• TRUE per‑thread delay (45–60 seconds) – no more burst sending
• Thread‑safe CSV updates (prevents file corruption)
• Regex email validation (blocks malformed addresses)
• SMTP retry logic with exponential backoff
• Environment‑driven configuration (.env)
• Full logging (console + file)
• Resume extraction via PyPDF2 + local Ollama AI
"""

import os
import csv
import time
import re
import random
import smtplib
import logging
import threading
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.encoders import encode_base64
from typing import List, Dict, Optional

import ollama
import PyPDF2
from dotenv import load_dotenv

# ═══════════════════════════════════════════════════════════════════
# Configuration – loaded from .env or environment
# ═══════════════════════════════════════════════════════════════════
load_dotenv()

MAILBOX_CSV = os.getenv("MAILBOX_CSV", "mailboxes.csv")
LEADS_CSV = os.getenv("LEADS_CSV", "leads.csv")
RESUME_PATH = os.getenv("RESUME_PATH", "my_resume.pdf")

MODEL_NAME = os.getenv("OLLAMA_MODEL", "llama3.2")
MAX_RESUME_CHARS = int(os.getenv("MAX_RESUME_CHARS", "3000"))

SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))

GLOBAL_DAILY_LIMIT = int(os.getenv("GLOBAL_DAILY_LIMIT", "0"))   # 0 = unlimited
MIN_THROTTLE_SEC = int(os.getenv("MIN_THROTTLE_SEC", "45"))
MAX_THROTTLE_SEC = int(os.getenv("MAX_THROTTLE_SEC", "60"))
RETRY_ATTEMPTS = int(os.getenv("RETRY_ATTEMPTS", "3"))
RETRY_DELAY_SEC = int(os.getenv("RETRY_DELAY_SEC", "30"))
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "3"))                 # parallel threads

LOG_FILE = os.getenv("LOG_FILE", "outreach.log")

# ═══════════════════════════════════════════════════════════════════
# Logging Setup
# ═══════════════════════════════════════════════════════════════════
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [Thread-%(thread)d] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════
# Thread‑safe synchronization primitives
# ═══════════════════════════════════════════════════════════════════
csv_write_lock = threading.Lock()        # protects CSV file writes
mailbox_lock = threading.Lock()          # protects shared mailbox state

# Shared mutable state (protected by mailbox_lock)
total_sent_today = 0
mailbox_index = 0                        # rotation pointer

# ═══════════════════════════════════════════════════════════════════
# CSV File Handling & Auto‑Reset
# ═══════════════════════════════════════════════════════════════════
def load_csv(file_path: str) -> List[Dict[str, str]]:
    """Load CSV and return list of dicts."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Required file not found: {file_path}")
    with open(file_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"CSV file {file_path} has no header row.")
        return [row for row in reader]

def save_csv_thread_safe(file_path: str, data: List[Dict[str, str]]) -> None:
    """Thread‑safe CSV write using a lock."""
    with csv_write_lock:
        if not data:
            return
        fieldnames = list(data[0].keys())
        try:
            with open(file_path, mode="w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(data)
        except PermissionError:
            logger.warning(f"⚠️ Cannot update '{file_path}' – close it in Excel first.")

def check_and_reset_daily_counters(mailboxes: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Reset sent_today to 0 if the file was last modified on a previous day."""
    if not os.path.exists(MAILBOX_CSV):
        return mailboxes

    file_mod_time = os.path.getmtime(MAILBOX_CSV)
    file_date = datetime.fromtimestamp(file_mod_time).date()
    today = datetime.now().date()

    if file_date < today:
        logger.info("🌅 New day – resetting all daily counters to 0.")
        for mb in mailboxes:
            mb["sent_today"] = "0"
        save_csv_thread_safe(MAILBOX_CSV, mailboxes)
    else:
        logger.info("📅 Same day – continuing with existing counts.")
    return mailboxes

# ═══════════════════════════════════════════════════════════════════
# Email Validation (Regex guard against malformed addresses)
# ═══════════════════════════════════════════════════════════════════
def validate_email_format(email: str) -> bool:
    """Return True if email passes a basic structural check."""
    pattern = r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$"
    return bool(re.match(pattern, email.strip()))

# ═══════════════════════════════════════════════════════════════════
# Resume Text Extraction
# ═══════════════════════════════════════════════════════════════════
def extract_resume_text(pdf_path: str) -> str:
    """Extract text from a PDF resume (limited to MAX_RESUME_CHARS)."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"Resume PDF not found: {pdf_path}")

    logger.info("Extracting resume text for AI context...")
    try:
        text = ""
        with open(pdf_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + " "
        return text[:MAX_RESUME_CHARS]
    except Exception as e:
        logger.error(f"Failed to extract PDF text: {e}")
        raise

# ═══════════════════════════════════════════════════════════════════
# AI Email Generation (Ollama)
# ═══════════════════════════════════════════════════════════════════
def generate_email_body(company: str, owner: str, role: str, resume_text: str) -> str:
    """Use local Ollama to write a tailored application email."""
    prompt = f"""
You are an expert professional writing a job application email on my behalf.
Here is the raw text from my actual resume for context:
{resume_text}

Based ONLY on my resume above, write a highly professional, concise email (under 120 words) to {owner} at {company} applying for the {role} position.

CRITICAL INSTRUCTIONS:
1. Mention 1-2 skills/projects from my resume that match the {role} position.
2. State that my full resume is attached.
3. Politely ask to schedule an interview.
4. Do NOT use placeholders like '[Your Name]'. Write the email directly.
"""
    try:
        response = ollama.generate(model=MODEL_NAME, prompt=prompt)
        body = response["response"].strip()
        if not body:
            raise ValueError("AI returned empty response")
        return body
    except Exception as e:
        logger.warning(f"AI generation failed: {e}. Using fallback template.")
        return (
            f"Dear {owner},\n\n"
            f"I am writing to apply for the {role} position at {company}. "
            f"Please find my detailed resume attached. I would welcome the opportunity to interview.\n\n"
            f"Best regards,"
        )

# ═══════════════════════════════════════════════════════════════════
# SMTP Sender with Retry
# ═══════════════════════════════════════════════════════════════════
def send_email(sender_email: str, sender_password: str,
               recipient: str, subject: str, body: str) -> bool:
    """Build and send email, retrying on failure."""
    msg = MIMEMultipart()
    msg["From"] = sender_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    # Attach resume
    try:
        with open(RESUME_PATH, "rb") as f:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(f.read())
        encode_base64(part)
        part.add_header(
            "Content-Disposition",
            f'attachment; filename="{os.path.basename(RESUME_PATH)}"'
        )
        msg.attach(part)
    except Exception as e:
        logger.error(f"Failed to attach resume: {e}")
        return False

    # Send with retries
    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.sendmail(sender_email, recipient, msg.as_string())
            logger.info(f"✅ Email sent to {recipient} (attempt {attempt})")
            return True
        except smtplib.SMTPException as e:
            logger.error(f"SMTP error on attempt {attempt}/{RETRY_ATTEMPTS}: {e}")
        except Exception as e:
            logger.error(f"Unexpected error sending: {e}")
        if attempt < RETRY_ATTEMPTS:
            time.sleep(RETRY_DELAY_SEC)
    return False

# ═══════════════════════════════════════════════════════════════════
# Worker Task – executed concurrently for each lead
# ═══════════════════════════════════════════════════════════════════
def process_lead(lead: Dict[str, str], mailboxes: List[Dict[str, str]],
                 resume_text: str) -> None:
    """Thread worker: handles one lead from selection to send with isolated throttle."""
    global total_sent_today, mailbox_index

    # Extract and sanitise fields
    company = lead.get("company_name", "").strip()
    owner = lead.get("owner_name", "").strip()
    role = lead.get("job_role", "").strip()
    recipient = lead.get("email", "").strip()

    # Skip if any field missing or email malformed
    if not all([company, owner, role, recipient]):
        return
    if not validate_email_format(recipient):
        logger.warning(f"⛔ Skipping malformed email: '{recipient}'")
        return

    # ── Select a mailbox (thread‑safe) ──
    active_mailbox = None
    with mailbox_lock:
        # Check global limit
        if GLOBAL_DAILY_LIMIT > 0 and total_sent_today >= GLOBAL_DAILY_LIMIT:
            return

        attempts = 0
        while attempts < len(mailboxes):
            mb = mailboxes[mailbox_index]
            sent = int(mb["sent_today"])
            limit = int(mb["max_daily_limit"])

            if sent < limit:
                active_mailbox = mb
                # Immediately reserve the slot (optimistic increment)
                mb["sent_today"] = str(sent + 1)
                total_sent_today += 1
                mailbox_index = (mailbox_index + 1) % len(mailboxes)
                break

            mailbox_index = (mailbox_index + 1) % len(mailboxes)
            attempts += 1

    if not active_mailbox:
        logger.warning("🛑 No available mailboxes – daily limits reached.")
        return

    logger.info(f"🚀 Sending to {recipient} via {active_mailbox['email']}")

    # ── Generate AI body ──
    body = generate_email_body(company, owner, role, resume_text)
    subject = f"Application for {company} – {role}"

    # ── Send email ──
    success = send_email(
        sender_email=active_mailbox["email"],
        sender_password=active_mailbox["password"],
        recipient=recipient,
        subject=subject,
        body=body,
    )

    # ── Post‑send state update ──
    if success:
        # Persist updated counters to disk
        save_csv_thread_safe(MAILBOX_CSV, mailboxes)
        logger.info(f"✅ Successfully delivered to {recipient}")
    else:
        logger.error(f"❌ Delivery failed to {recipient}")
        # Roll back the optimistic increment (thread‑safe)
        with mailbox_lock:
            active_mailbox["sent_today"] = str(int(active_mailbox["sent_today"]) - 1)
            total_sent_today -= 1

    # ── NEW: Isolated True Thread Throttle Delay ──
    # Each worker thread freezes itself completely after sending, preventing bursts.
    thread_delay = random.randint(MIN_THROTTLE_SEC, MAX_THROTTLE_SEC)
    logger.info(f"⏳ Worker thread freezing for {thread_delay}s to safeguard account integrity...")
    time.sleep(thread_delay)

# ═══════════════════════════════════════════════════════════════════
# Main Orchestrator
# ═══════════════════════════════════════════════════════════════════
def main() -> None:
    global total_sent_today, mailbox_index

    logger.info("=== Multi‑Mailbox AI Outreach Engine (Ultimate) ===")

    # 1. Load data files
    try:
        leads = load_csv(LEADS_CSV)
        mailboxes = load_csv(MAILBOX_CSV)
    except Exception as e:
        logger.critical(f"Data load failure: {e}")
        return

    if not leads or not mailboxes:
        logger.critical("Leads or mailbox list is empty. Aborting.")
        return

    # 2. Validate mailbox columns
    required_cols = {"email", "password", "sent_today", "max_daily_limit"}
    if not required_cols.issubset(mailboxes[0].keys()):
        missing = required_cols - set(mailboxes[0].keys())
        logger.critical(f"Mailbox CSV missing columns: {missing}")
        return

    # 3. Auto‑reset daily counters if new day
    mailboxes = check_and_reset_daily_counters(mailboxes)

    # 4. Extract resume once
    resume_text = extract_resume_text(RESUME_PATH)

    # 5. Initialise global counter from current CSV state
    with mailbox_lock:
        total_sent_today = sum(int(mb["sent_today"]) for mb in mailboxes)
        mailbox_index = 0

    logger.info(f"Leads: {len(leads)} | Mailboxes: {len(mailboxes)} | "
                f"Already sent today: {total_sent_today} | Workers: {MAX_WORKERS}")

    # 6. Parallel execution pool
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = []
        for idx, lead in enumerate(leads):
            # Submit a worker thread for each lead
            futures.append(executor.submit(process_lead, lead, mailboxes, resume_text))

            # FIXED: Stagger thread submissions to avoid instant AI‑generation bursts
            # Only wait if this is not the last lead
            if idx < len(leads) - 1:
                launch_stagger = random.randint(15, 25)   # seconds between thread launches
                logger.debug(f"⏱️ Waiting {launch_stagger}s before launching next thread...")
                time.sleep(launch_stagger)

        # Wait for all tasks to complete
        for future in as_completed(futures):
            try:
                future.result()  # raise any exceptions
            except Exception as e:
                logger.error(f"Unhandled exception in worker thread: {e}")

    logger.info("=== Multi‑Threaded Outreach Cycle Complete ===")

if __name__ == "__main__":
    main()