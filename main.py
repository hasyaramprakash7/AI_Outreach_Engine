#!/usr/bin/env python3
"""
Multi-Mailbox AI Outreach Engine – Production Version with Auto‑Reset
Sends personalized job application emails using local Ollama and rotating SMTP mailboxes.
Automatically resets daily counters if run on a new day.
"""

import os
import csv
import time
import random
import smtplib
import logging
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.encoders import encode_base64
from typing import List, Dict, Optional

import ollama
import PyPDF2
from dotenv import load_dotenv

# ----------------------------------------------------------------------
# Configuration – loaded from .env or environment
# ----------------------------------------------------------------------
load_dotenv()

# Files
MAILBOX_CSV = os.getenv("MAILBOX_CSV", "mailboxes.csv")
LEADS_CSV = os.getenv("LEADS_CSV", "leads.csv")
RESUME_PATH = os.getenv("RESUME_PATH", "Pentako_Hasya_Ram_Prakash.pdf")

# AI
MODEL_NAME = os.getenv("OLLAMA_MODEL", "llama3.2")
MAX_RESUME_CHARS = int(os.getenv("MAX_RESUME_CHARS", "3000"))

# SMTP server (pre‑configured for Gmail)
SMTP_SERVER = os.getenv("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))

# Throttle & limits
GLOBAL_DAILY_LIMIT = int(os.getenv("GLOBAL_DAILY_LIMIT", "0"))
MIN_THROTTLE_SEC = int(os.getenv("MIN_THROTTLE_SEC", "45"))
MAX_THROTTLE_SEC = int(os.getenv("MAX_THROTTLE_SEC", "60"))
RETRY_ATTEMPTS = int(os.getenv("RETRY_ATTEMPTS", "3"))
RETRY_DELAY_SEC = int(os.getenv("RETRY_DELAY_SEC", "30"))

# Logging
LOG_FILE = os.getenv("LOG_FILE", "outreach.log")

# ----------------------------------------------------------------------
# Logging Setup
# ----------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# File Handling & Auto-Reset Logic
# ----------------------------------------------------------------------
def load_csv(file_path: str) -> List[Dict[str, str]]:
    """Load CSV and return list of dicts, ensuring required columns exist."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Required file not found: {file_path}")

    with open(file_path, encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None:
            raise ValueError(f"CSV file {file_path} has no header row.")
        return [row for row in reader]

def save_csv(file_path: str, data: List[Dict[str, str]]) -> None:
    """Write list of dicts back to CSV safely."""
    if not data:
        return
    fieldnames = list(data[0].keys())
    try:
        with open(file_path, mode="w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(data)
    except PermissionError:
        logger.warning(f"⚠️ Cannot update '{file_path}' because it is open in Excel. Close it soon!")

def check_and_reset_daily_counters(mailboxes: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Checks the last modified date of the file. If it's a new day, resets counters to 0."""
    if not os.path.exists(MAILBOX_CSV):
        return mailboxes

    # Get the last modified date of the file
    file_mod_time = os.path.getmtime(MAILBOX_CSV)
    file_date = datetime.fromtimestamp(file_mod_time).date()
    today_date = datetime.now().date()

    # If the last time we modified the file was yesterday or earlier, wipe counters!
    if file_date < today_date:
        logger.info("🌅 New day detected! Automatically resetting all mailbox counters to 0.")
        for mb in mailboxes:
            mb["sent_today"] = "0"
        save_csv(MAILBOX_CSV, mailboxes)
    else:
        logger.info("📅 Same day detected. Continuing with existing mailbox counts.")
        
    return mailboxes

# ----------------------------------------------------------------------
# Resume Extraction
# ----------------------------------------------------------------------
def extract_resume_text(pdf_path: str) -> str:
    """Extract text from a PDF resume, limited to MAX_RESUME_CHARS characters."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"Resume PDF not found: {pdf_path}")

    logger.info("Extracting text from resume...")
    try:
        text = ""
        with open(pdf_path, "rb") as f:
            reader = PyPDF2.PdfReader(f)
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + " "
        truncated = text[:MAX_RESUME_CHARS]
        logger.info(f"Extracted {len(truncated)} characters for AI context.")
        return truncated
    except Exception as e:
        logger.error(f"Failed to extract PDF text: {e}")
        raise

# ----------------------------------------------------------------------
# AI Generation via Ollama
# ----------------------------------------------------------------------
def generate_email_body(company: str, owner: str, role: str, resume_text: str) -> str:
    """Prompt Ollama to write a customised job application email."""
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

# ----------------------------------------------------------------------
# SMTP Dispatch with retry
# ----------------------------------------------------------------------
def send_email(
    sender_email: str,
    sender_password: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: Optional[str] = None,
) -> bool:
    """Build and send an email via SMTP, with configurable retries."""
    msg = MIMEMultipart()
    msg["From"] = sender_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain"))

    if attachment_path:
        try:
            with open(attachment_path, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
            encode_base64(part)
            part.add_header(
                "Content-Disposition",
                f'attachment; filename="{os.path.basename(attachment_path)}"',
            )
            msg.attach(part)
        except Exception as e:
            logger.error(f"Failed to attach resume: {e}")
            return False

    for attempt in range(1, RETRY_ATTEMPTS + 1):
        try:
            with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.sendmail(sender_email, recipient, msg.as_string())
            logger.info(f"Email sent cleanly (attempt {attempt})")
            return True
        except Exception as e:
            logger.error(f"SMTP error on attempt {attempt}/{RETRY_ATTEMPTS}: {e}")
            if attempt < RETRY_ATTEMPTS:
                time.sleep(RETRY_DELAY_SEC)
    return False

# ----------------------------------------------------------------------
# Main Engine
# ----------------------------------------------------------------------
def main() -> None:
    logger.info("=== Starting Multi-Mailbox AI Outreach Engine ===")

    # 1. Load lists
    try:
        leads = load_csv(LEADS_CSV)
        mailboxes = load_csv(MAILBOX_CSV)
    except Exception as e:
        logger.critical(f"Failed to load data files: {e}")
        return

    if not leads or not mailboxes:
        logger.critical("Data files are empty – aborting.")
        return

    # Validate mailbox columns
    required_mailbox_cols = {"email", "password", "sent_today", "max_daily_limit"}
    if not required_mailbox_cols.issubset(mailboxes[0].keys()):
        missing = required_mailbox_cols - set(mailboxes[0].keys())
        logger.critical(f"Mailbox CSV missing columns: {missing}")
        return

    # 2. RUN AUTO-RESET CHECK BEFORE DOING ANYTHING ELSE
    mailboxes = check_and_reset_daily_counters(mailboxes)

    # 3. Extract resume once
    resume_text = extract_resume_text(RESUME_PATH)

    # 4. Prepare tracking
    total_sent_today = sum(int(mb["sent_today"]) for mb in mailboxes)
    logger.info(f"Loaded {len(leads)} leads, {len(mailboxes)} mailboxes. "
                f"Already sent today: {total_sent_today}")

    mailbox_index = 0  # start rotation

    for lead_idx, lead in enumerate(leads):
        # --- Global daily cap ---
        if GLOBAL_DAILY_LIMIT > 0 and total_sent_today >= GLOBAL_DAILY_LIMIT:
            logger.info("Global daily limit reached. Stopping.")
            break

        try:
            company = lead.get("company_name", "").strip()
            owner = lead.get("owner_name", "").strip()
            role = lead.get("job_role", "").strip()
            recipient = lead.get("email", "").strip()

            if not all([company, owner, role, recipient]):
                logger.warning(f"Lead #{lead_idx + 1} is missing required fields. Skipping.")
                continue

            logger.info(f"--- Processing {recipient} ({company}) ---")

            # --- Select an available mailbox ---
            attempts = 0
            active_mailbox = None
            while attempts < len(mailboxes):
                mb = mailboxes[mailbox_index]
                sent = int(mb["sent_today"])
                limit = int(mb["max_daily_limit"])
                if sent < limit:
                    active_mailbox = mb
                    break
                mailbox_index = (mailbox_index + 1) % len(mailboxes)
                attempts += 1

            if not active_mailbox:
                logger.warning("🛑 All configured mailboxes have hit their limits for today. Stopping.")
                break

            logger.info(f"Using mailbox {active_mailbox['email']} "
                        f"({active_mailbox['sent_today']}/{active_mailbox['max_daily_limit']} sent today)")

            # --- Generate email body ---
            body = generate_email_body(company, owner, role, resume_text)

            # --- Send email ---
            subject = f"Application for {company} – {role}"
            success = send_email(
                sender_email=active_mailbox["email"],
                sender_password=active_mailbox["password"],
                recipient=recipient,
                subject=subject,
                body=body,
                attachment_path=RESUME_PATH,
            )

            # --- Update counters and save ---
            if success:
                active_mailbox["sent_today"] = str(sent + 1)
                total_sent_today += 1
                save_csv(MAILBOX_CSV, mailboxes)  # persist
                logger.info(f"✅ Email sent to {recipient}. Total sent today: {total_sent_today}")
            else:
                logger.error(f"❌ Failed to send to {recipient} after {RETRY_ATTEMPTS} attempts.")

            # --- Rotate mailbox for next lead ---
            mailbox_index = (mailbox_index + 1) % len(mailboxes)

            # --- Human‑like throttle ---
            if lead_idx < len(leads) - 1:
                delay = random.randint(MIN_THROTTLE_SEC, MAX_THROTTLE_SEC)
                logger.info(f"⏳ Waiting {delay}s before next lead...")
                time.sleep(delay)

        except Exception as e:
            logger.exception(f"Unexpected error processing lead #{lead_idx + 1}: {e}")
            continue

    logger.info("=== Outreach cycle complete ===")

if __name__ == "__main__":
    main()