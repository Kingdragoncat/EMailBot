#!/usr/bin/env python3
"""
Email Manager Discord Bot
Discord bot for managing self-hosted email accounts
"""

import discord
from discord import app_commands
import subprocess
import os
import re
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

# Configuration
AUTHORIZED_USER_IDS = []  # List of admin Discord user IDs
MAIL_NAMESPACE = "mail-dev"
MAIL_DEPLOYMENT = "mailserver-dev"
ASSIGNMENTS_FILE = "/var/lib/mail-bot/assignments.json"  # Mailbox assignments
NOREPLY_EMAIL = "noreply@example.com"
NOREPLY_PASSWORD = None  # Set from environment
SMTP_SERVER = "YOUR_SERVER_IP"
SMTP_PORT = 587
IMAP_SERVER = "YOUR_SERVER_IP"
IMAP_PORT = 993
SUPPORTED_DOMAINS = ["example.com", "example2.com"]  # Supported email domains

# Bot setup
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)
tree = app_commands.CommandTree(client)


def is_admin(user_id: int) -> bool:
    """Check if user is an admin"""
    return user_id in AUTHORIZED_USER_IDS


def load_assignments() -> dict:
    """Load mailbox assignments from file
    Format: {
        "email@example.com": {
            "users": [123, 456],
            "readonly": [789]  # Users who can view but not change password
        }
    }
    """
    if not os.path.exists(ASSIGNMENTS_FILE):
        return {}
    try:
        with open(ASSIGNMENTS_FILE, 'r') as f:
            data = json.load(f)
            # Migrate old format to new format
            migrated = {}
            for email, value in data.items():
                if isinstance(value, list):
                    # Old format: just a list of user IDs
                    migrated[email] = {"users": value, "readonly": []}
                else:
                    # New format
                    migrated[email] = value
            return migrated
    except:
        return {}


def save_assignments(assignments: dict):
    """Save mailbox assignments to file"""
    with open(ASSIGNMENTS_FILE, 'w') as f:
        json.dump(assignments, f, indent=2)


def can_manage_email(user_id: int, email: str, require_write: bool = False) -> bool:
    """Check if user can manage a specific email

    Args:
        user_id: Discord user ID
        email: Email address
        require_write: If True, check for write permission (password change)
    """
    # Admins can do everything
    if is_admin(user_id):
        return True

    # Check if user is assigned to this mailbox
    assignments = load_assignments()
    if email not in assignments:
        return False

    mailbox = assignments[email]

    # Check if user has full access
    if user_id in mailbox.get("users", []):
        return True

    # Check if user has read-only access
    if user_id in mailbox.get("readonly", []):
        return not require_write  # Can access but not write if require_write=True

    return False


def is_authorized(interaction: discord.Interaction) -> bool:
    """Check if user is authorized (admin only)"""
    return is_admin(interaction.user.id)


def validate_email(email: str) -> bool:
    """Validate email format for supported domains"""
    for domain in SUPPORTED_DOMAINS:
        pattern = r'^[a-zA-Z0-9._%+-]+@' + re.escape(domain) + r'$'
        if re.match(pattern, email):
            return True
    return False


def get_email_list() -> list[str]:
    """Get list of all email accounts for autocomplete"""
    try:
        success, output = kubectl_exec(["setup", "email", "list"])
        if success and output:
            return [acc.strip('* ') for acc in output.strip().split('\n') if acc.strip()]
        return []
    except:
        return []


async def email_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete for email addresses"""
    emails = get_email_list()

    # Filter emails based on what user is typing
    if current:
        emails = [email for email in emails if current.lower() in email.lower()]

    # Return up to 25 choices (Discord limit)
    return [
        app_commands.Choice(name=email, value=email)
        for email in emails[:25]
    ]


def kubectl_exec(command: list) -> tuple[bool, str]:
    """Execute kubectl command to mail server"""
    try:
        full_cmd = [
            "kubectl", "exec", "-n", MAIL_NAMESPACE,
            f"deployment/{MAIL_DEPLOYMENT}", "--"
        ] + command

        result = subprocess.run(
            full_cmd,
            capture_output=True,
            text=True,
            timeout=30
        )

        output = result.stdout + result.stderr
        return result.returncode == 0, output.strip()
    except subprocess.TimeoutExpired:
        return False, "Command timed out"
    except Exception as e:
        return False, f"Error: {str(e)}"


@tree.command(name="mail-add", description="Create a new email account")
@app_commands.describe(
    email="Email address (user@example.com)",
    password="Password for the account"
)
async def mail_add(interaction: discord.Interaction, email: str, password: str):
    """Create a new email account"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Unauthorized", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    if len(password) < 8:
        await interaction.followup.send(
            "❌ Password must be at least 8 characters",
            ephemeral=True
        )
        return

    success, output = kubectl_exec(["setup", "email", "add", email, password])

    if success:
        await interaction.followup.send(
            f"✅ Created email account: `{email}`\n"
            f"**IMAP**: YOUR_SERVER_IP:993 (SSL/TLS)\n"
            f"**SMTP**: YOUR_SERVER_IP:587 (STARTTLS)",
            ephemeral=True
        )
    else:
        await interaction.followup.send(
            f"❌ Failed to create account:\n```{output}```",
            ephemeral=True
        )


@tree.command(name="mail-delete", description="Delete an email account")
@app_commands.describe(email="Email address to delete")
@app_commands.autocomplete(email=email_autocomplete)
async def mail_delete(interaction: discord.Interaction, email: str):
    """Delete an email account"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Unauthorized", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    success, output = kubectl_exec(["setup", "email", "del", email])

    # If mailbox directory doesn't exist, manually remove from database
    if not success and "does not exist" in output:
        username = email.split('@')[0]
        # Manually remove from postfix-accounts.cf
        remove_success, remove_output = kubectl_exec([
            "sh", "-c",
            f"sed -i '/{email}/d' /tmp/docker-mailserver/postfix-accounts.cf && supervisorctl restart postfix dovecot"
        ])

        if remove_success or "started" in remove_output:
            await interaction.followup.send(
                f"✅ Deleted email account: `{email}` (forced - mailbox didn't exist)",
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                f"❌ Failed to force delete:\n```{remove_output}```",
                ephemeral=True
            )
    elif success:
        await interaction.followup.send(
            f"✅ Deleted email account: `{email}`",
            ephemeral=True
        )
    else:
        await interaction.followup.send(
            f"❌ Failed to delete account:\n```{output}```",
            ephemeral=True
        )


@tree.command(name="mail-create-app", description="Create email account for app/service use with SMTP/IMAP credentials")
@app_commands.describe(
    email="Email address (e.g., noreply@example.com, support@example2.com)",
    purpose="What will use this email? (e.g., Website Contact Form, Discord Bot, Notifications)"
)
async def mail_create_app(interaction: discord.Interaction, email: str, purpose: str):
    """Create an email account for application/service use and provide SMTP/IMAP setup"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Admin only", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Generate secure password
    import secrets
    import string
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    password = ''.join(secrets.choice(alphabet) for _ in range(20))

    # Create account
    success, output = kubectl_exec(["setup", "email", "add", email, password])

    if not success:
        await interaction.followup.send(
            f"❌ Failed to create account:\n```{output}```",
            ephemeral=True
        )
        return

    # Format credentials message
    credentials_msg = f"""✅ **App Email Account Created**

📧 **Email**: `{email}`
🎯 **Purpose**: {purpose}
🔐 **Password**: ||`{password}`|| (click to reveal)

━━━━━━━━━━━━━━━━━━━━━━━━━━━
📨 **SMTP Configuration (Sending Email)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Server**: `{SMTP_SERVER}`
**Port**: `{SMTP_PORT}`
**Security**: STARTTLS
**Authentication**: Required
**Username**: `{email}`
**Password**: (see above)

━━━━━━━━━━━━━━━━━━━━━━━━━━━
📬 **IMAP Configuration (Reading Email)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Server**: `{IMAP_SERVER}`
**Port**: `{IMAP_PORT}`
**Security**: SSL/TLS
**Username**: `{email}`
**Password**: (see above)

━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔧 **Quick Setup Examples**
━━━━━━━━━━━━━━━━━━━━━━━━━━━

**Python (smtplib):**
```python
import smtplib
from email.mime.text import MIMEText

msg = MIMEText("Your message here")
msg['From'] = '{email}'
msg['To'] = 'recipient@example.com'
msg['Subject'] = 'Test Email'

with smtplib.SMTP('{SMTP_SERVER}', {SMTP_PORT}) as server:
    server.starttls()
    server.login('{email}', 'YOUR_PASSWORD')
    server.send_message(msg)
```

**Node.js (nodemailer):**
```javascript
const nodemailer = require('nodemailer');

const transporter = nodemailer.createTransport({{
  host: '{SMTP_SERVER}',
  port: {SMTP_PORT},
  secure: false,
  auth: {{
    user: '{email}',
    pass: 'YOUR_PASSWORD'
  }}
}});

await transporter.sendMail({{
  from: '{email}',
  to: 'recipient@example.com',
  subject: 'Test Email',
  text: 'Your message here'
}});
```

**PHP (PHPMailer):**
```php
$mail = new PHPMailer(true);
$mail->isSMTP();
$mail->Host = '{SMTP_SERVER}';
$mail->Port = {SMTP_PORT};
$mail->SMTPAuth = true;
$mail->Username = '{email}';
$mail->Password = 'YOUR_PASSWORD';
$mail->SMTPSecure = PHPMailer::ENCRYPTION_STARTTLS;

$mail->setFrom('{email}');
$mail->addAddress('recipient@example.com');
$mail->Subject = 'Test Email';
$mail->Body = 'Your message here';
$mail->send();
```

**Environment Variables (Recommended):**
```bash
SMTP_HOST={SMTP_SERVER}
SMTP_PORT={SMTP_PORT}
SMTP_USER={email}
SMTP_PASS=YOUR_PASSWORD
SMTP_SECURE=starttls

IMAP_HOST={IMAP_SERVER}
IMAP_PORT={IMAP_PORT}
IMAP_USER={email}
IMAP_PASS=YOUR_PASSWORD
```

💾 **Save these credentials securely!** Use `/mail-app-info {email}` to retrieve them again.
🔄 Use `/mail-password {email}` to change the password if needed.
❌ Use `/mail-delete {email}` to remove this account."""

    await interaction.followup.send(credentials_msg, ephemeral=True)


@tree.command(name="mail-app-info", description="Get SMTP/IMAP credentials for an app email account")
@app_commands.describe(
    email="Email address"
)
@app_commands.autocomplete(email=email_autocomplete)
async def mail_app_info(interaction: discord.Interaction, email: str):
    """Retrieve SMTP/IMAP setup information for an email account"""
    if not can_manage_email(interaction.user.id, email):
        await interaction.response.send_message(
            "❌ You don't have permission to manage this email",
            ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Check if email exists
    success, output = kubectl_exec(["setup", "email", "list"])
    if not success or email not in output:
        await interaction.followup.send(
            f"❌ Email account `{email}` not found",
            ephemeral=True
        )
        return

    info_msg = f"""📧 **Email Account Information**

**Email**: `{email}`

━━━━━━━━━━━━━━━━━━━━━━━━━━━
📨 **SMTP Configuration (Sending)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Server**: `{SMTP_SERVER}`
**Port**: `{SMTP_PORT}`
**Security**: STARTTLS
**Username**: `{email}`
**Password**: (use your account password)

━━━━━━━━━━━━━━━━━━━━━━━━━━━
📬 **IMAP Configuration (Reading)**
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**Server**: `{IMAP_SERVER}`
**Port**: `{IMAP_PORT}`
**Security**: SSL/TLS
**Username**: `{email}`
**Password**: (use your account password)

━━━━━━━━━━━━━━━━━━━━━━━━━━━
🔧 **Connection String Formats**
━━━━━━━━━━━━━━━━━━━━━━━━━━━

**SMTP URL:**
`smtp://{email}:PASSWORD@{SMTP_SERVER}:{SMTP_PORT}?tls=starttls`

**IMAP URL:**
`imap://{email}:PASSWORD@{IMAP_SERVER}:{IMAP_PORT}?tls=ssl`

**Environment Variables:**
```
SMTP_HOST={SMTP_SERVER}
SMTP_PORT={SMTP_PORT}
SMTP_USER={email}
SMTP_SECURE=starttls

IMAP_HOST={IMAP_SERVER}
IMAP_PORT={IMAP_PORT}
IMAP_USER={email}
```

🔄 Use `/mail-password {email}` to change the password.
💡 Use `/mail-setup {email}` for email client setup guides."""

    await interaction.followup.send(info_msg, ephemeral=True)


@tree.command(name="mail-list", description="List all email accounts")
async def mail_list(interaction: discord.Interaction):
    """List all email accounts"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Unauthorized", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    success, output = kubectl_exec(["setup", "email", "list"])

    if success and output:
        accounts = [acc.strip('* ') for acc in output.strip().split('\n') if acc.strip()]
        formatted = '\n'.join([f"• {acc}" for acc in accounts])
        await interaction.followup.send(
            f"📧 **Email Accounts** ({len(accounts)}):\n{formatted}",
            ephemeral=True
        )
    elif success:
        await interaction.followup.send("📧 No email accounts found", ephemeral=True)
    else:
        await interaction.followup.send(
            f"❌ Failed to list accounts:\n```{output}```",
            ephemeral=True
        )


@tree.command(name="mail-password", description="Change email account password")
@app_commands.describe(
    email="Email address",
    new_password="New password"
)
@app_commands.autocomplete(email=email_autocomplete)
async def mail_password(interaction: discord.Interaction, email: str, new_password: str):
    """Change email account password"""
    if not can_manage_email(interaction.user.id, email, require_write=True):
        await interaction.response.send_message("❌ Unauthorized - You don't have permission to change this mailbox password (read-only access)", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    if len(new_password) < 8:
        await interaction.followup.send(
            "❌ Password must be at least 8 characters",
            ephemeral=True
        )
        return

    success, output = kubectl_exec(["setup", "email", "update", email, new_password])

    if success:
        await interaction.followup.send(
            f"✅ Updated password for: `{email}`",
            ephemeral=True
        )
    else:
        await interaction.followup.send(
            f"❌ Failed to update password:\n```{output}```",
            ephemeral=True
        )


@tree.command(name="mail-status", description="Check mail server status")
async def mail_status(interaction: discord.Interaction):
    """Check mail server status"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Unauthorized", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    try:
        # Get pod status
        pod_result = subprocess.run(
            ["kubectl", "get", "pods", "-n", MAIL_NAMESPACE, "-l", "app.kubernetes.io/name=mailserver", "-o", "jsonpath={.items[0].status.phase}"],
            capture_output=True,
            text=True,
            timeout=10
        )

        pod_status = pod_result.stdout.strip()

        # Get mail queue
        success, queue_output = kubectl_exec(["postqueue", "-p"])
        queue_count = "0"
        if "Mail queue is empty" in queue_output:
            queue_count = "0"
        else:
            # Try to extract queue count
            lines = [l for l in queue_output.split('\n') if l.strip()]
            if lines:
                queue_count = str(len(lines) - 1)  # Rough estimate

        status_emoji = "🟢" if pod_status == "Running" else "🔴"

        await interaction.followup.send(
            f"{status_emoji} **Mail Server Status**\n"
            f"**Pod**: {pod_status}\n"
            f"**Mail Queue**: {queue_count} messages\n"
            f"**Server**: mail.example.com\n"
            f"**Ports**: SMTP=32373, Submission=587, IMAPS=993",
            ephemeral=True
        )
    except Exception as e:
        await interaction.followup.send(
            f"❌ Failed to get status: {str(e)}",
            ephemeral=True
        )


@tree.command(name="mail-setup", description="Get email client setup instructions")
@app_commands.describe(
    email="Your email address (e.g., yourname@example.com)",
    client="Email client you want to use"
)
@app_commands.autocomplete(email=email_autocomplete)
@app_commands.choices(client=[
    app_commands.Choice(name="Gmail", value="gmail"),
    app_commands.Choice(name="iCloud Mail", value="icloud"),
    app_commands.Choice(name="Outlook / Hotmail", value="outlook"),
    app_commands.Choice(name="Apple Mail (Mac/iOS)", value="applemail"),
    app_commands.Choice(name="Thunderbird", value="thunderbird"),
    app_commands.Choice(name="Android Mail", value="android"),
    app_commands.Choice(name="Windows Mail", value="windowsmail"),
    app_commands.Choice(name="Manual (any client)", value="manual"),
])
async def mail_setup(interaction: discord.Interaction, email: str, client: app_commands.Choice[str]):
    """Provide setup instructions for email clients"""
    if not can_manage_email(interaction.user.id, email):
        await interaction.response.send_message("❌ Unauthorized - You don't have permission to manage this mailbox", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Check if email exists
    success, output = kubectl_exec(["setup", "email", "list"])
    if not success or email not in output:
        await interaction.followup.send(
            f"❌ Email account `{email}` not found. Create it first with `/mail-add`",
            ephemeral=True
        )
        return

    # Generate instructions based on client
    instructions = {
        "gmail": f"""
📧 **Gmail Setup for {email}**

**Method: Check Mail from Other Accounts**

1. Open Gmail → Settings (⚙️) → "See all settings"
2. Go to **"Accounts and Import"** tab
3. Click **"Add a mail account"** under "Check mail from other accounts"
4. Enter: `{email}`
5. Select **"Import emails from my other account (POP3)"** or use IMAP instructions below
6. Configure:
   - **Server**: `YOUR_SERVER_IP`
   - **Port**: `993`
   - **Username**: `{email}`
   - **Password**: Your account password
   - Enable SSL: ✅ Yes

**To SEND as {email}:**
1. In same settings, click **"Add another email address"**
2. Enter `{email}` as name
3. SMTP Settings:
   - **Server**: `YOUR_SERVER_IP`
   - **Port**: `587`
   - **Username**: `{email}`
   - **Password**: Your account password
   - **TLS**: ✅ Yes

✅ Done! You can now receive and send as {email} in Gmail!
""",
        "icloud": f"""
📧 **iCloud Mail Setup for {email}**

**iPhone/iPad:**
1. Settings → Mail → Accounts
2. Tap **"Add Account"** → **"Other"**
3. Tap **"Add Mail Account"**
4. Fill in:
   - Name: Your name
   - Email: `{email}`
   - Password: Your account password
   - Description: MythoPay Mail

**Incoming (IMAP):**
   - Host: `YOUR_SERVER_IP`
   - Port: `993`
   - Username: `{email}`
   - SSL: ✅ ON

**Outgoing (SMTP):**
   - Host: `YOUR_SERVER_IP`
   - Port: `587`
   - Username: `{email}`
   - SSL: ✅ ON

✅ Save and you're done!
""",
        "outlook": f"""
📧 **Outlook Setup for {email}**

**Outlook.com / Hotmail:**
1. Settings (⚙️) → View all Outlook settings
2. Mail → Sync email
3. Click **"Add a connected account"**
4. Choose **"Other email accounts"**
5. Configure:
   - **Email**: `{email}`
   - **Password**: Your account password
   - **Server**: `YOUR_SERVER_IP:993` (IMAP)
   - **Outgoing**: `YOUR_SERVER_IP:587` (SMTP)
   - **Encryption**: SSL/TLS

**Desktop Outlook:**
1. File → Add Account
2. Choose **"Manual setup"**
3. IMAP Settings:
   - Server: `YOUR_SERVER_IP`
   - Port: `993`
   - Encryption: SSL/TLS
4. SMTP Settings:
   - Server: `YOUR_SERVER_IP`
   - Port: `587`
   - Encryption: STARTTLS

✅ All set!
""",
        "applemail": f"""
📧 **Apple Mail Setup for {email}**

**Mac:**
1. Mail → Preferences → Accounts
2. Click **"+"** to add account
3. Choose **"Other Mail Account"**
4. Enter:
   - Name: Your name
   - Email: `{email}`
   - Password: Your account password
5. Click "Sign In"

**Manual Configuration:**
   - IMAP Server: `YOUR_SERVER_IP:993`
   - SMTP Server: `YOUR_SERVER_IP:587`
   - Authentication: Password
   - Encryption: SSL/TLS

**iOS (iPhone/iPad):**
   Same as iCloud instructions!

✅ Ready to use!
""",
        "thunderbird": f"""
📧 **Thunderbird Setup for {email}**

1. Menu → Account Settings → Account Actions
2. Click **"Add Mail Account"**
3. Enter:
   - Your name
   - Email: `{email}`
   - Password: Your account password
4. Click **"Continue"** → **"Manual config"**

**Incoming (IMAP):**
   - Protocol: IMAP
   - Server: `YOUR_SERVER_IP`
   - Port: `993`
   - SSL: SSL/TLS
   - Authentication: Normal password
   - Username: `{email}`

**Outgoing (SMTP):**
   - Server: `YOUR_SERVER_IP`
   - Port: `587`
   - SSL: STARTTLS
   - Authentication: Normal password
   - Username: `{email}`

5. Click **"Done"**

✅ You're all set!
""",
        "android": f"""
📧 **Android Mail Setup for {email}**

**Gmail App:**
1. Open Gmail → Menu (☰)
2. Scroll down → Settings
3. Tap **"Add account"** → **"Other"**
4. Enter `{email}` → Next
5. Choose **"Personal (IMAP)"**
6. Enter your password

**Incoming:**
   - Server: `YOUR_SERVER_IP`
   - Port: `993`
   - Security: SSL/TLS

**Outgoing:**
   - Server: `YOUR_SERVER_IP`
   - Port: `587`
   - Security: STARTTLS

**Samsung Email / Native Apps:**
Similar steps - choose IMAP/SMTP and use above settings

✅ Done!
""",
        "windowsmail": f"""
📧 **Windows Mail Setup for {email}**

**Windows 10/11 Mail App:**
1. Open Mail app
2. Settings (⚙️) → Manage Accounts
3. Click **"Add account"**
4. Choose **"Advanced setup"**
5. Select **"Internet email"**

**Settings:**
   - Email: `{email}`
   - Username: `{email}`
   - Password: Your account password

   **Incoming:**
   - Server: `YOUR_SERVER_IP:993`
   - Account type: IMAP4
   - Require SSL: ✅ Yes

   **Outgoing:**
   - Server: `YOUR_SERVER_IP:587`
   - Require SSL: ✅ Yes
   - Require auth: ✅ Yes

6. Click **"Sign in"**

✅ All set!
""",
        "manual": f"""
📧 **Manual Setup for {email}**

**Use these settings in ANY email client:**

**📥 INCOMING (IMAP):**
   - Server: `YOUR_SERVER_IP`
   - Port: `993`
   - Security: SSL/TLS
   - Username: `{email}`
   - Password: Your account password

**📤 OUTGOING (SMTP):**
   - Server: `YOUR_SERVER_IP`
   - Port: `587`
   - Security: STARTTLS
   - Username: `{email}`
   - Password: Your account password
   - Authentication: ✅ Required

**Alternative Ports:**
   - SMTP (no auth): Port 32373
   - Submission (auth): Port 587 ← Use this one

**🔒 Security:**
   - All connections encrypted
   - DKIM signatures enabled
   - SPF/DMARC configured

✅ Works with any IMAP/SMTP client!
"""
    }

    instruction_text = instructions.get(client.value, instructions["manual"])

    await interaction.followup.send(
        instruction_text,
        ephemeral=True
    )


@tree.command(name="mail-assign", description="[ADMIN] Assign user(s) to manage a mailbox")
@app_commands.describe(
    email="Email address to assign",
    users="Users to assign (space-separated @mentions or IDs)",
    readonly="Read-only access (can view/setup but not change password)"
)
@app_commands.autocomplete(email=email_autocomplete)
@app_commands.choices(readonly=[
    app_commands.Choice(name="Full Access (can change password)", value="false"),
    app_commands.Choice(name="Read-Only (cannot change password)", value="true"),
])
async def mail_assign(interaction: discord.Interaction, email: str, users: str, readonly: app_commands.Choice[str]):
    """Assign user(s) to manage a mailbox"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Admin only", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Check if email exists
    success, output = kubectl_exec(["setup", "email", "list"])
    if not success or email not in output:
        await interaction.followup.send(
            f"❌ Email account `{email}` not found. Create it first with `/mail-add`",
            ephemeral=True
        )
        return

    # Parse multiple users (space-separated)
    user_tokens = users.split()
    user_ids = []

    for token in user_tokens:
        user_id = None
        if token.startswith('<@') and token.endswith('>'):
            # Discord mention format <@123456789> or <@!123456789>
            user_id = int(token.strip('<@!>'))
        else:
            try:
                user_id = int(token)
            except ValueError:
                await interaction.followup.send(
                    f"❌ Invalid user format: `{token}`. Use @mention or user ID",
                    ephemeral=True
                )
                return
        user_ids.append(user_id)

    # Load assignments and add users
    assignments = load_assignments()
    if email not in assignments:
        assignments[email] = {"users": [], "readonly": []}

    is_readonly = readonly.value == "true"
    target_list = "readonly" if is_readonly else "users"
    other_list = "users" if is_readonly else "readonly"

    added_users = []
    already_assigned = []

    for user_id in user_ids:
        # Check if already in this list
        if user_id in assignments[email][target_list]:
            already_assigned.append(user_id)
            continue

        # Remove from other list if present
        if user_id in assignments[email][other_list]:
            assignments[email][other_list].remove(user_id)

        # Add to target list
        assignments[email][target_list].append(user_id)
        added_users.append(user_id)

    save_assignments(assignments)

    response_parts = []
    if added_users:
        user_mentions = ', '.join([f"<@{uid}>" for uid in added_users])
        access_type = "read-only access" if is_readonly else "full access"
        response_parts.append(f"✅ Assigned {user_mentions} to `{email}` with **{access_type}**")

        if is_readonly:
            response_parts.append("📖 They can: View setup instructions, check status")
            response_parts.append("🚫 They cannot: Change password")
        else:
            response_parts.append("🔓 They can: Change password, view setup, check status")

    if already_assigned:
        user_mentions = ', '.join([f"<@{uid}>" for uid in already_assigned])
        response_parts.append(f"⚠️ Already assigned: {user_mentions}")

    await interaction.followup.send('\n'.join(response_parts), ephemeral=True)


@tree.command(name="mail-unassign", description="[ADMIN] Remove user assignment from a mailbox")
@app_commands.describe(
    email="Email address",
    users="Users to remove (space-separated @mentions or IDs)"
)
@app_commands.autocomplete(email=email_autocomplete)
async def mail_unassign(interaction: discord.Interaction, email: str, users: str):
    """Remove user(s) assignment from a mailbox"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Admin only", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Parse multiple users
    user_tokens = users.split()
    user_ids = []

    for token in user_tokens:
        user_id = None
        if token.startswith('<@') and token.endswith('>'):
            user_id = int(token.strip('<@!>'))
        else:
            try:
                user_id = int(token)
            except ValueError:
                await interaction.followup.send(
                    f"❌ Invalid user format: `{token}`. Use @mention or user ID",
                    ephemeral=True
                )
                return
        user_ids.append(user_id)

    # Load assignments and remove users
    assignments = load_assignments()
    if email not in assignments:
        await interaction.followup.send(
            f"⚠️ No assignments found for `{email}`",
            ephemeral=True
        )
        return

    removed_users = []
    not_assigned = []

    for user_id in user_ids:
        # Check both full access and read-only lists
        was_removed = False
        if user_id in assignments[email].get("users", []):
            assignments[email]["users"].remove(user_id)
            was_removed = True
        if user_id in assignments[email].get("readonly", []):
            assignments[email]["readonly"].remove(user_id)
            was_removed = True

        if was_removed:
            removed_users.append(user_id)
        else:
            not_assigned.append(user_id)

    # Clean up empty mailbox entry
    if not assignments[email].get("users") and not assignments[email].get("readonly"):
        del assignments[email]

    save_assignments(assignments)

    response_parts = []
    if removed_users:
        user_mentions = ', '.join([f"<@{uid}>" for uid in removed_users])
        response_parts.append(f"✅ Removed {user_mentions} from `{email}` management")

    if not_assigned:
        user_mentions = ', '.join([f"<@{uid}>" for uid in not_assigned])
        response_parts.append(f"⚠️ Not assigned: {user_mentions}")

    await interaction.followup.send('\n'.join(response_parts), ephemeral=True)


@tree.command(name="mail-assignments", description="View mailbox assignments")
async def mail_assignments(interaction: discord.Interaction):
    """View mailbox assignments"""
    # Admins see all, regular users see their own
    is_user_admin = is_admin(interaction.user.id)

    await interaction.response.defer(ephemeral=True)

    assignments = load_assignments()

    if not assignments:
        await interaction.followup.send(
            "📭 No mailbox assignments found",
            ephemeral=True
        )
        return

    if is_user_admin:
        # Show all assignments
        lines = ["📋 **All Mailbox Assignments**\n"]
        for email, perms in assignments.items():
            full_access = perms.get("users", [])
            readonly = perms.get("readonly", [])

            parts = []
            if full_access:
                full_mentions = ', '.join([f"<@{uid}>" for uid in full_access])
                parts.append(f"🔓 Full: {full_mentions}")
            if readonly:
                readonly_mentions = ', '.join([f"<@{uid}>" for uid in readonly])
                parts.append(f"📖 Read-only: {readonly_mentions}")

            if parts:
                lines.append(f"**{email}**\n  " + '\n  '.join(parts))

        await interaction.followup.send(
            '\n\n'.join(lines),
            ephemeral=True
        )
    else:
        # Show only this user's assignments
        user_mailboxes = []
        for email, perms in assignments.items():
            if interaction.user.id in perms.get("users", []):
                user_mailboxes.append((email, "🔓 Full Access"))
            elif interaction.user.id in perms.get("readonly", []):
                user_mailboxes.append((email, "📖 Read-Only"))

        if not user_mailboxes:
            await interaction.followup.send(
                "📭 You are not assigned to any mailboxes",
                ephemeral=True
            )
            return

        lines = ["📧 **Your Mailbox Assignments**\n"]
        lines.extend([f"• {email} - {access}" for email, access in user_mailboxes])

        await interaction.followup.send(
            '\n'.join(lines),
            ephemeral=True
        )


def send_automated_email(to_email: str, template_name: str, **kwargs) -> tuple[bool, str]:
    """Send automated email using template"""
    templates = {
        "welcome": {
            "subject": f"Welcome to {DOMAIN}! 🎉",
            "body": f"""Hello!

Welcome to your new {DOMAIN} email account!

Your email is now ready to use: {to_email}

📧 **Get Started:**
To connect your email to apps, use the `/mail-setup` command in Discord, or use these settings:

**Email Settings:**
• IMAP: {IMAP_SERVER}:{IMAP_PORT} (SSL/TLS)
• SMTP: {SMTP_SERVER}:{SMTP_PORT} (STARTTLS)
• Username: {to_email}
• Password: Your account password

**Quick Setup:**
• Gmail: Add via "Check mail from other accounts"
• iPhone: Settings → Mail → Add Account → Other
• Android: Gmail app → Add account → Other
• Desktop: Any IMAP/SMTP client

Need help? Contact us on Discord!

Best regards,
The {DOMAIN} Team

---
Automated message from {NOREPLY_EMAIL}
"""
        },
        "app_linking": {
            "subject": f"How to Link Your {DOMAIN} Email",
            "body": f"""Hello!

Here's how to link {to_email} to popular email apps:

📱 **GMAIL**
1. Settings → Accounts → "Check mail from other accounts"
2. Add mail account: {to_email}
3. Server: {IMAP_SERVER}:{IMAP_PORT} (SSL)
4. To send: Add email → SMTP {SMTP_SERVER}:{SMTP_PORT} (TLS)

🍎 **APPLE MAIL (iPhone/Mac)**
1. Settings → Mail → Accounts → Add Account → Other
2. Enter {to_email} and password
3. IMAP: {IMAP_SERVER}:{IMAP_PORT}
4. SMTP: {SMTP_SERVER}:{SMTP_PORT}

📧 **OUTLOOK**
1. File → Add Account → Manual setup
2. IMAP: {IMAP_SERVER}:{IMAP_PORT} (SSL/TLS)
3. SMTP: {SMTP_SERVER}:{SMTP_PORT} (STARTTLS)

🤖 **ANDROID**
1. Gmail app → Settings → Add account → Other
2. Choose Personal (IMAP)
3. Incoming: {IMAP_SERVER}:{IMAP_PORT} (SSL)
4. Outgoing: {SMTP_SERVER}:{SMTP_PORT} (STARTTLS)

Need more help? Use `/mail-setup` in Discord!

Best regards,
The {DOMAIN} Team
"""
        },
        "test": {
            "subject": f"Test Email from {DOMAIN}",
            "body": f"""Hello!

This is a test email to {to_email}.

If you're reading this, your mailbox is working! ✅

• Email: {to_email}
• IMAP: {IMAP_SERVER}:{IMAP_PORT}
• SMTP: {SMTP_SERVER}:{SMTP_PORT}

Sent at {datetime.now().strftime('%Y-%m-%d %H:%M:%S UTC')}

Best regards,
The {DOMAIN} Team
"""
        }
    }

    if template_name not in templates:
        return False, f"Template '{template_name}' not found"

    try:
        template = templates[template_name]

        # Create message
        msg = MIMEMultipart('alternative')
        msg['From'] = f"{DOMAIN} <{NOREPLY_EMAIL}>"
        msg['To'] = to_email
        msg['Subject'] = template["subject"]

        # Attach body
        msg.attach(MIMEText(template["body"], 'plain'))

        # Send email
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=30) as server:
            server.starttls()
            server.login(NOREPLY_EMAIL, NOREPLY_PASSWORD)
            server.send_message(msg)

        return True, f"Sent '{template_name}' email to {to_email}"

    except Exception as e:
        return False, f"Failed to send: {str(e)}"


@tree.command(name="mail-send", description="[ADMIN] Send automated email to user")
@app_commands.describe(
    email="Recipient email address",
    template="Email template to send"
)
@app_commands.autocomplete(email=email_autocomplete)
@app_commands.choices(template=[
    app_commands.Choice(name="Welcome Email", value="welcome"),
    app_commands.Choice(name="App Linking Instructions", value="app_linking"),
    app_commands.Choice(name="Test Email", value="test"),
])
async def mail_send(interaction: discord.Interaction, email: str, template: app_commands.Choice[str]):
    """Send automated email"""
    if not is_authorized(interaction):
        await interaction.response.send_message("❌ Admin only", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    if not validate_email(email):
        await interaction.followup.send(
            f"❌ Invalid email format. Must be: user@example.com or user@example2.com",
            ephemeral=True
        )
        return

    # Check if noreply account is configured
    if not NOREPLY_PASSWORD:
        await interaction.followup.send(
            "❌ Noreply account not configured. Set NOREPLY_PASSWORD environment variable.",
            ephemeral=True
        )
        return

    # Send email
    success, message = send_automated_email(email, template.value)

    if success:
        await interaction.followup.send(
            f"✅ {message}\n📧 Template: **{template.name}**",
            ephemeral=True
        )
    else:
        await interaction.followup.send(
            f"❌ {message}",
            ephemeral=True
        )


@tree.command(name="mail-domains", description="Show available email domains")
async def mail_domains(interaction: discord.Interaction):
    """Show available email domains"""
    domains_text = f"""📧 **Available Email Domains**

You can create email accounts with these domains:

"""
    for i, domain in enumerate(SUPPORTED_DOMAINS, 1):
        domains_text += f"**{i}.** `@{domain}`\n"

    domains_text += f"""
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**📨 Server Information**
━━━━━━━━━━━━━━━━━━━━━━━━━━━
**SMTP** (Sending): {SMTP_SERVER}:{SMTP_PORT} (STARTTLS)
**IMAP** (Reading): {IMAP_SERVER}:{IMAP_PORT} (SSL/TLS)

**Examples:**
• `support@example.com`
• `noreply@example2.com`
• `contact@example.com`

Use `/mail-create-app` or `/mail-add` to create accounts!
"""
    await interaction.response.send_message(domains_text, ephemeral=True)


@tree.command(name="mail-help", description="Show help for mail commands")
async def mail_help(interaction: discord.Interaction):
    """Show help"""
    help_text = """
📧 **Mail Manager Bot Commands**

**For Everyone:**
**/mail-setup** `email` `client` - Get setup instructions for email clients
**/mail-password** `email` `new_password` - Change password
**/mail-app-info** `email` - Get SMTP/IMAP credentials for apps
**/mail-assignments** - View your mailboxes
**/mail-status** - Check server status
**/mail-domains** - Show available email domains

**Admin Only:**
**/mail-add** `email` `password` - Create regular email account
**/mail-create-app** `email` `purpose` - Create app email with SMTP/IMAP setup
**/mail-delete** `email` - Delete account
**/mail-list** - List all accounts
**/mail-assign** `email` `@user` - Assign user to mailbox
**/mail-unassign** `email` `@user` - Remove assignment

**📋 Permission System:**
• Admins - Full access to all commands
• Assigned Users - Manage only their assigned mailboxes
• Read-only Users - View info but can't change passwords

**🔧 App Email Accounts:**
Use `/mail-create-app` to create emails for:
• Website contact forms
• Discord bots / automation
• Application notifications
• Service accounts

**Connection Info:**
• IMAP: YOUR_SERVER_IP:993 (SSL/TLS)
• SMTP: YOUR_SERVER_IP:587 (STARTTLS)
• Domains: @example.com, @example2.com
"""
    await interaction.response.send_message(help_text, ephemeral=True)


@client.event
async def on_ready():
    await tree.sync()
    print(f"✅ Logged in as {client.user}")
    print(f"📧 Mail Manager Bot ready!")
    print(f"🔐 Authorized User IDs: {', '.join(map(str, AUTHORIZED_USER_IDS))}")
    print(f"📬 Managing: {MAIL_NAMESPACE}/{MAIL_DEPLOYMENT}")


if __name__ == "__main__":
    # Check for Discord token
    token = os.getenv("DISCORD_BOT_TOKEN")
    if not token:
        print("❌ Error: DISCORD_BOT_TOKEN environment variable not set")
        print("\nUsage:")
        print("  export DISCORD_BOT_TOKEN='your-bot-token'")
        print("  export AUTHORIZED_USER_ID='your-discord-user-id'")
        print("  python3 mail-manager-bot.py")
        exit(1)

    # Check for authorized user IDs (comma-separated)
    user_ids_str = os.getenv("AUTHORIZED_USER_IDS")
    if not user_ids_str:
        print("❌ Error: AUTHORIZED_USER_IDS environment variable not set")
        print("\nUsage:")
        print("  export DISCORD_BOT_TOKEN='your-bot-token'")
        print("  export AUTHORIZED_USER_IDS='123456789,987654321'")
        print("  python3 mail-manager-bot.py")
        exit(1)

    try:
        AUTHORIZED_USER_IDS.extend([int(uid.strip()) for uid in user_ids_str.split(',')])
    except ValueError:
        print("❌ Error: AUTHORIZED_USER_IDS must be comma-separated Discord user IDs (numeric)")
        exit(1)

    print(f"🚀 Starting Mail Manager Bot...")
    print(f"🔐 Authorized User IDs: {', '.join(map(str, AUTHORIZED_USER_IDS))}")

    client.run(token)
