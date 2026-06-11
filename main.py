import os
import csv
import time
import random
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.encoders import encode_base64
import ollama
import PyPDF2  # <-- NEW: The PDF extraction engine

# ==========================================
# ⚙️ CORE ENGINE CONFIGURATION
# ==========================================
MAILBOX_CSV = "mailboxes.csv"
LEADS_CSV = "leads.csv"
RESUME_PATH = "Pentako_Hasya_Ram_Prakash.pdf"
MODEL_NAME = "llama3.2"  # Ensure this model is pulled locally via Ollama

# SMTP Settings for Google/Gmail
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587

# ==========================================
# 📂 FILE HANDLING & MEMORY SYNC
# ==========================================
def load_csv_data(file_path):
    """Reads a CSV file into a memory list of dictionaries."""
    if not os.path.exists(file_path):
        return []
    with open(file_path, mode='r', encoding='utf-8') as f:
        return list(csv.DictReader(f))

def save_mailbox_state(mailboxes):
    """Instantly rewrites the mailbox CSV to save updated daily counts to disk."""
    if not mailboxes:
        return
    fieldnames = mailboxes[0].keys()
    with open(MAILBOX_CSV, mode='w', encoding='utf-8', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(mailboxes)

# ==========================================
# 📄 NEW: RESUME EXTRACTION (RAG PIPELINE)
# ==========================================
def extract_resume_text(pdf_path):
    """Opens your PDF, extracts all the text, and holds it in memory."""
    print("📄 Scanning and extracting resume data into AI memory...")
    try:
        text = ""
        with open(pdf_path, 'rb') as file:
            reader = PyPDF2.PdfReader(file)
            for page in reader.pages:
                if page.extract_text():
                    text += page.extract_text() + " "
        
        # We limit the text to 3000 characters to keep the AI processing extremely fast
        return text[:3000] 
    except Exception as e:
        print(f"❌ Error reading PDF for AI context: {e}")
        return ""

# ==========================================
# 🧠 UPGRADED LOCAL AI GENERATION (OLLAMA)
# ==========================================
def generate_ai_body(company, owner, role, resume_text):
    """Prompts the local offline Ollama server using your actual resume data."""
    prompt = f"""
    You are an expert professional writing a job application email on my behalf. 
    
    Here is the raw text from my actual resume for context:
    {resume_text}

    Based ONLY on my resume above, write a highly professional, concise email (under 120 words) to {owner} at {company} applying for the {role} position.
    
    CRITICAL INSTRUCTIONS:
    1. Specifically mention 1 or 2 skills or past projects from my resume that perfectly match the {role} position.
    2. State clearly that my full resume is attached to this email.
    3. Ask politely to schedule an interview.
    4. Do not use placeholders like '[Your Name]'. Write the natural email directly.
    """
    try:
        response = ollama.generate(model=MODEL_NAME, prompt=prompt)
        return response['response'].strip()
    except Exception as e:
        print(f"⚠️ AI generation issue: {e}. Using fallback template.")
        return f"Dear {owner},\n\nI am applying for the open {role} position at {company}. Please review my attached resume. I look forward to connecting.\n\nBest regards,"

# ==========================================
# ✉️ NETWORK TRANSMISSION (SMTP)
# ==========================================
def dispatch_email(sender_info, target_email, company, text_body):
    """Logs into the designated mailbox and pushes the packed payload."""
    msg = MIMEMultipart()
    msg['From'] = sender_info['email']
    msg['To'] = target_email
    msg['Subject'] = f"Application for {company} - Interview Schedule Request"
    
    # Attach AI Text
    msg.attach(MIMEText(text_body, 'plain'))

    # Attach PDF Resume
    try:
        with open(RESUME_PATH, "rb") as attachment:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(attachment.read())
            encode_base64(part)
            part.add_header("Content-Disposition", f"attachment; filename={os.path.basename(RESUME_PATH)}")
            msg.attach(part)
    except Exception as e:
        print(f"❌ Resume attach failed: {e}")
        return False

    # Execute TLS Handshake and Send
    try:
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.starttls()
        server.login(sender_info['email'], sender_info['password'])
        server.sendmail(sender_info['email'], target_email, msg.as_string())
        server.quit()
        return True
    except Exception as e:
        print(f"❌ Mailbox {sender_info['email']} failed network transmission: {e}")
        return False

# ==========================================
# 🚀 MASTER EXECUTION LOOP
# ==========================================
def main():
    # 1. System Boot & Verification
    print("Initiating Multi-Mailbox AI Outreach Engine...")
    leads = load_csv_data(LEADS_CSV)
    mailboxes = load_csv_data(MAILBOX_CSV)

    if not leads:
        print(f"❌ Critical Error: Could not find '{LEADS_CSV}' or it is empty.")
        return
    if not mailboxes:
        print(f"❌ Critical Error: Could not find '{MAILBOX_CSV}' or it is empty.")
        return
    if not os.path.exists(RESUME_PATH):
        print(f"❌ Critical Error: Could not find '{RESUME_PATH}'.")
        return

    print(f"✅ Architecture online. Loaded {len(leads)} leads and {len(mailboxes)} rotation mailboxes.")
    
    # 2. Extract Resume Data into Memory
    Pentako_Hasya_Ram_Prakash_content = extract_resume_text(RESUME_PATH)
    
    mailbox_index = 0  # Starting point for mailbox rotation pointer
    
    # 3. Iterate through Target Companies
    for lead_idx, lead in enumerate(leads):
        target_email = lead['email'].strip()
        company = lead['company_name'].strip()
        owner = lead['owner_name'].strip()
        role = lead['job_role'].strip()

        print("\n" + "="*60)
        print(f"⚡ Processing Lead [{lead_idx + 1}/{len(leads)}]: {target_email} ({company})")

        # 4. Smart Availability Scan (The Gatekeeper)
        active_mailbox = None
        attempts = 0
        
        while attempts < len(mailboxes):
            current_box = mailboxes[mailbox_index]
            sent = int(current_box['sent_today'])
            limit = int(current_box['max_daily_limit'])

            if sent < limit:
                active_mailbox = current_box
                break
            
            # If current mailbox is full, step forward to the next one
            mailbox_index = (mailbox_index + 1) % len(mailboxes)
            attempts += 1

        if not active_mailbox:
            print("🛑 Execution suspended: ALL configured mailboxes have hit their maximum daily limits.")
            break

        print(f"🔄 Account Locked In -> {active_mailbox['email']} (Daily Usage: {active_mailbox['sent_today']}/{active_mailbox['max_daily_limit']})")

        # 5. Generate AI Content (Now passing the resume context!)
        print("🧠 Local AI analyzing resume and generating tailored payload...")
        ai_body = generate_ai_body(company, owner, role, Pentako_Hasya_Ram_Prakash_content)

        # 6. Transmit Package
        print(f"📨 Transmitting packet to {target_email}...")
        success = dispatch_email(active_mailbox, target_email, company, ai_body)

        # 7. Real-Time State Preservation
        if success:
            print("✅ Delivery Confirmed!")
            # Increment memory counter and instantly save to disk
            active_mailbox['sent_today'] = str(int(active_mailbox['sent_today']) + 1)
            save_mailbox_state(mailboxes)
        else:
            print("⚠️ Transmission failed. Skipping to next lead.")

        # Advance pointer for the next lead to distribute load evenly
        mailbox_index = (mailbox_index + 1) % len(mailboxes)

        # 8. Human Mimicry Delay (Throttling)
        if lead_idx < len(leads) - 1:
            wait_time = random.randint(45, 60)
            print(f"⏳ Engine Freezing for {wait_time} seconds to bypass automated spam filters...")
            time.sleep(wait_time)

    print("\n🏁 Master processing cycle complete. Engine powering down.")

if __name__ == "__main__":
    main()