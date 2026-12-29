import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import logging
import asyncio

from core.config import LOCAL_MODE, settings

logger = logging.getLogger(__name__)

def panel_link(page: str) -> str:
    """The panel keeps the page behind a #, so every server that has its files can open the link."""
    return f"{settings.FRONTEND_URL}/#/{page}"

def can_send_email() -> bool:
    return LOCAL_MODE or bool(settings.SMTP_HOST and settings.SMTP_USER)

async def send_email(to: str, subject: str, body: str) -> None:
    """Sends a plain text email asynchronously (fire and forget)."""
    if LOCAL_MODE:  # On your own computer the mail is only shown, so its link can be tried.
        logger.warning("Mail to %s: %s\n%s", to, subject, body)
        return

    def _send():
        try:
            if not settings.SMTP_HOST or not settings.SMTP_USER:
                logger.warning("SMTP not configured. Skipping email send.")
                return

            msg = MIMEMultipart()
            msg["From"] = settings.SMTP_USER
            msg["To"] = to
            msg["Subject"] = subject
            msg.attach(MIMEText(body, "plain"))

            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
                server.starttls()
                server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
                server.send_message(msg)
                
            logger.info(f"Email sent successfully to {to}")
        except Exception as e:
            logger.error(f"Failed to send email to {to}: {e}")

    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, _send)

def build_approval_request_email(requester_email: str, message: str | None, team_url: str) -> tuple[str, str]:
    subject = "New Admin Panel Access Request"
    body = "A new access request has been submitted for the admin panel.\n\n"
    body += f"Requester: {requester_email}\n"
    if message:
        body += f"Message: {message}\n"
    body += f"\nSign in and decide about it on the Team page:\n{team_url}\n"
    return subject, body

def build_confirmation_email(url: str) -> tuple[str, str]:
    subject = "Confirm your email address"
    body = "Somebody made an account for the Brocco admin panel with this address.\n\n"
    body += f"If it was you, sign in and open this link within 48 hours:\n{url}\n\n"
    body += "If it was not you, ignore this mail. Without the link the account gets no access.\n"
    return subject, body

def build_approval_confirmation_email(requester_email: str) -> tuple[str, str]:
    subject = "Admin Panel Access Approved"
    body = f"Hello {requester_email},\n\nYour request for access to the admin panel has been approved.\n"
    body += f"You can now sign in at:\n{settings.FRONTEND_URL}\n"
    return subject, body
