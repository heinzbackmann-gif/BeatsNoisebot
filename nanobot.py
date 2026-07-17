import logging
import sqlite3
import aiohttp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, 
    CommandHandler, 
    CallbackQueryHandler, 
    MessageHandler, 
    filters, 
    ContextTypes
)

# Logging konfigurieren
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# --- KONFIGURATION ---
TOKEN = "8936939369:AAHWdOrRWrphe8AUKMI1oirs7a7xiw9I8Qg"
BOT_RECEIVER_WALLET = "rEmpfaengerWalletHierEintragen"  # Deine Empfänger-Wallet

# --- DATENBANK SETUP ---
def init_db():
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    # Tabelle für User-Wallets und Bezahlstatus
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            wallet TEXT,
            paid INTEGER DEFAULT 0
        )
    """)
    # Tabelle für die globalen Bot-Einstellungen (Multicoin)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    
    # Standardwerte setzen falls noch nicht vorhanden
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('coin_ticker', 'BEATS')")
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('coin_issuer', 'rHerausgeberAdresseDesTokensHierEintragen')")
    cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('required_amount', '1.0')")
    
    conn.commit()
    conn.close()

# Hilfsfunktionen für Settings
def get_setting(key, default=""):
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    conn.close()
    return row[0] if row else default

def set_setting(key, value):
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()

# Hilfsfunktionen für User
def get_user(user_id):
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    cursor.execute("SELECT wallet, paid FROM users WHERE user_id = ?", (str(user_id),))
    row = cursor.fetchone()
    conn.close()
    if row:
        return {"wallet": row[0], "paid": bool(row[1])}
    return {"wallet": None, "paid": False}

def update_wallet(user_id, wallet):
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO users (user_id, wallet, paid) 
        VALUES (?, ?, 0) 
        ON CONFLICT(user_id) DO UPDATE SET wallet = excluded.wallet, paid = 0
    """, (str(user_id), wallet))
    conn.commit()
    conn.close()

def set_user_paid(user_id, status=True):
    conn = sqlite3.connect("beats_bot.db")
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET paid = ? WHERE user_id = ?", (1 if status else 0, str(user_id)))
    conn.commit()
    conn.close()

# --- XRPL MULTICOIN VERIFIKATION ---
async def verify_xrpl_payment(user_wallet: str) -> bool:
    """Überprüft Zahlungen auf dem XRPL basierend auf den aktuellen Einstellungen."""
    if not user_wallet or not BOT_RECEIVER_WALLET:
        return False
        
    coin_ticker = get_setting("coin_ticker").upper()
    coin_issuer = get_setting("coin_issuer")
    try:
        required_amount = float(get_setting("required_amount", "1.0"))
    except ValueError:
        required_amount = 1.0

    url = "https://xrplcluster.com/"
    payload = {
        "method": "account_tx",
        "params": [
            {
                "account": BOT_RECEIVER_WALLET,
                "ledger_index_min": -1,
                "ledger_index_max": -1,
                "limit": 30
            }
        ]
    }
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload) as response:
                if response.status != 200:
                    return False
                data = await response.json()
                
                transactions = data.get("result", {}).get("transactions", [])
                for tx_wrapper in transactions:
                    tx = tx_wrapper.get("tx", {})
                    
                    # Nur erfolgreiche Zahlungen berücksichtigen
                    if tx.get("TransactionType") == "Payment" and tx_wrapper.get("meta", {}).get("TransactionResult") == "tesSUCCESS":
                        sender = tx.get("Account")
                        destination = tx.get("Destination")
                        amount_raw = tx.get("Amount")
                        
                        if sender == user_wallet and destination == BOT_RECEIVER_WALLET:
                            # Fall A: Standard XRP Zahlung (Wird als String in Drops geliefert)
                            if coin_ticker == "XRP":
                                if isinstance(amount_raw, str):
                                    value_xrp = float(amount_raw) / 1000000.0
                                    if value_xrp >= required_amount:
                                        return True
                            
                            # Fall B: Eigener XRPL Token (z. B. BEATS - wird als JSON-Objekt geliefert)
                            elif isinstance(amount_raw, dict):
                                value = float(amount_raw.get("value", 0))
                                currency = amount_raw.get("currency")
                                issuer = amount_raw.get("issuer")
                                
                                # Stimmen Kürzel, Herausgeber-Adresse und Betrag überein?
                                if currency == coin_ticker and issuer == coin_issuer and value >= required_amount:
                                    return True
    except Exception as e:
        logging.error(f"Fehler beim Überprüfen der Blockchain: {e}")
    
    return False

# --- TELEGRAM BOT LOGIK ---

def build_menu_keyboard(user_data):
    keyboard = []
    
    keyboard.append([
        InlineKeyboardButton("💳 Anleitung Zahlung", callback_data='pay'),
        InlineKeyboardButton("🔑 Wallet verknüpfen", callback_data='prompt_wallet')
    ])
    
    if user_data["wallet"]:
        keyboard.append([
            InlineKeyboardButton("🔄 Zahlung auf Blockchain prüfen", callback_data='verify')
        ])
        
    keyboard.append([
        InlineKeyboardButton("❌ Menü schließen", callback_data='close')
    ])
    
    return InlineKeyboardMarkup(keyboard)

async def send_dashboard(chat_id, user_id, context, edit_message_id=None):
    user_data = get_user(user_id)
    coin_ticker = get_setting("coin_ticker")
    required_amount = get_setting("required_amount")
    
    wallet_display = f"`{user_data['wallet']}`" if user_data["wallet"] else "❌ Keine verknüpft"
    status_display = "✅ Verifiziert (Darf schreiben!)" if user_data["paid"] else "❌ Unbezahlt (Stummgeschaltet)"
    
    text = (
        "🎵 *BeatsNois Pay-to-Speak Dashboard* 🎵\n"
        "Verifiziere dich hier, um in der Chatgruppe schreiben zu können.\n\n"
        f"👤 *Deine User-ID:* `{user_id}`\n"
        f"🔑 *Verknüpfte Wallet:* {wallet_display}\n"
        f"💰 *Status:* {status_display}\n\n"
        "💡 *So einfach geht's:*\n"
        f"1. Verknüpfe oben deine XRPL-Wallet.\n"
        f"2. Sende mindestens *{required_amount} {coin_ticker}* an unsere Bot-Adresse:\n"
        f"`{BOT_RECEIVER_WALLET}`\n"
        "3. Klicke auf 'Zahlung prüfen', um deine Freischaltung abzuschließen."
    )
    
    reply_markup = build_menu_keyboard(user_data)
    
    if edit_message_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=edit_message_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode="Markdown"
            )
        except Exception:
            pass
    else:
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode="Markdown"
        )

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.message.reply_text("Bitte öffne einen Privat-Chat mit mir, um dein Dashboard zu verwalten! 😉")
        return
    await send_dashboard(update.effective_chat.id, update.effective_user.id, context)

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    user_data = get_user(user_id)
    
    if query.data == 'pay':
        coin_ticker = get_setting("coin_ticker")
        required_amount = get_setting("required_amount")
        instructions = (
            "ℹ️ *Zahlungsanweisung:*\n\n"
            f"Sende bitte genau *{required_amount} {coin_ticker}* an diese Adresse:\n"
            f"`{BOT_RECEIVER_WALLET}`\n\n"
            "⚠️ *Wichtig:* Die Transaktion muss von der Wallet gesendet werden, die du hier hinterlegt hast!"
        )
        await query.edit_message_text(
            text=instructions,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Zurück", callback_data='back')]]),
            parse_mode="Markdown"
        )
        
    elif query.data == 'prompt_wallet':
        await query.edit_message_text(
            text="✍️ Sende mir jetzt deine XRPL-Wallet-Adresse (beginnend mit 'r') als normale Textnachricht.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Abbrechen", callback_data='back')]])
        )
        context.user_data['waiting_for_wallet'] = True
        
    elif query.data == 'verify':
        if not user_data["wallet"]:
            await query.answer("Bitte hinterlege zuerst deine Wallet!", show_alert=True)
            return
            
        await query.edit_message_text("🔍 Überprüfe Transaktionen auf der Blockchain... Bitte einen Moment Geduld...")
        
        is_paid = await verify_xrpl_payment(user_data["wallet"])
        if is_paid:
            set_user_paid(user_id, True)
            await query.edit_message_text(
                text="🎉 *Verifizierung erfolgreich!* Du hast die Schreibrechte in der Gruppe freigeschaltet.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Zum Dashboard", callback_data='back')]]),
                parse_mode="Markdown"
            )
        else:
            await query.edit_message_text(
                text="❌ *Keine passende Zahlung verbucht.*\nBitte überprüfe den Betrag und ob die Transaktion von deiner verknüpften Wallet gesendet wurde.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Zum Dashboard", callback_data='back')]]),
                parse_mode="Markdown"
            )
        
    elif query.data == 'back':
        context.user_data['waiting_for_wallet'] = False
        await send_dashboard(query.message.chat_id, user_id, context, edit_message_id=query.message.message_id)
        
    elif query.data == 'close':
        await query.message.delete()

# --- PRIVATER EINGABE- & GRUPPEN-MUTE-HANDLER ---
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_type = update.effective_chat.type
    user_id = update.effective_user.id
    
    if chat_type == "private":
        if context.user_data.get('waiting_for_wallet'):
            wallet_address = update.message.text.strip()
            if not wallet_address.startswith('r') or len(wallet_address) < 25:
                await update.message.reply_text("❌ Ungültige Adresse! XRPL-Wallets fangen immer mit 'r' an. Versuche es noch einmal:")
                return
                
            update_wallet(user_id, wallet_address)
            context.user_data['waiting_for_wallet'] = False
            await update.message.reply_text(f"✅ Wallet erfolgreich verknüpft:\n`{wallet_address}`", parse_mode="Markdown")
            await send_dashboard(update.effective_chat.id, user_id, context)
            
    elif chat_type in ["group", "supergroup"]:
        user_data = get_user(user_id)
        
        if not user_data["paid"]:
            try:
                await update.message.delete()
                warn_msg = await update.message.reply_text(
                    f"⚠️ @{update.effective_user.username or update.effective_user.first_name}, "
                    f"dies ist eine *Pay-to-Speak* Gruppe. Bitte verifiziere dich zuerst privat beim Bot: @{context.bot.username}",
                    parse_mode="Markdown"
                )
                context.job_queue.run_once(lambda ctx: ctx.bot.delete_message(warn_msg.chat_id, warn_msg.message_id), 15)
            except Exception as e:
                logging.error(f"Konnte Stummschaltung nicht anwenden: {e}")

# --- ADMIN BEFEHLE (Für die Coin-Auswahl) ---
async def set_coin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Erlaubt es, das Token-System zu wechseln.
    Beispiel XRP:   /setcoin XRP 5
    Beispiel Token: /setcoin BEATS 1 rHerausgeberAdresse...
    """
    if not context.args or len(context.args) < 2:
        await update.message.reply_text(
            "ℹ️ *Verwendung für XRP:*\n`/setcoin XRP <Menge>`\n"
            "Beispiel: `/setcoin XRP 2.5`\n\n"
            "ℹ️ *Verwendung für andere XRPL-Token:*\n`/setcoin <Kürzel> <Menge> <Issuer_Wallet>`\n"
            "Beispiel: `/setcoin BEATS 1 rN7...`",
            parse_mode="Markdown"
        )
        return
        
    ticker = context.args[0].upper()
    amount = context.args[1]
    
    if ticker == "XRP":
        set_setting("coin_ticker", "XRP")
        set_setting("coin_issuer", "")
        set_setting("required_amount", amount)
        await update.message.reply_text(f"✅ Zahlungsbedingung geändert auf: *{amount} XRP*.", parse_mode="Markdown")
    else:
        if len(context.args) < 3:
            await update.message.reply_text("❌ Für benutzerdefinierte Token wird die Wallet-Adresse des Ausgebers (Issuer) benötigt!")
            return
        issuer = context.args[2]
        if not issuer.startswith("r"):
            await update.message.reply_text("❌ Die Issuer-Adresse muss mit 'r' beginnen.")
            return
            
        set_setting("coin_ticker", ticker)
        set_setting("coin_issuer", issuer)
        set_setting("required_amount", amount)
        await update.message.reply_text(
            f"✅ Zahlungsbedingung geändert auf:\n"
            f"• Token: *{ticker}*\n"
            f"• Menge: *{amount}*\n"
            f"• Issuer: `{issuer}`", 
            parse_mode="Markdown"
        )

def main():
    init_db()
    
    app = Application.builder().token(TOKEN).build()
    
    # Handlers registrieren
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("verify", start))
    app.add_handler(CommandHandler("setcoin", set_coin))
    
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    print("Multicoin-Bot gestartet...")
    app.run_polling()

if __name__ == '__main__':
    main()