import logging
import requests
from bs4 import BeautifulSoup
from telegram import Update
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler, MessageHandler, filters
import os
import asyncio
from flask import Flask, request, render_template_string
import threading

# Konfigürasyon
TOKEN = os.environ.get("TELEGRAM_TOKEN", "8241006335:AAGXj2Pea85N9GV2Yrs_dlU5qDZjh11cTWA")
TARGET_CHAT_ID = os.environ.get("TARGET_CHAT_ID", "8241006335")
GROUP_CHAT_ID = os.environ.get("GROUP_CHAT_ID", "@avrasyauniduyuru")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "izzetb61")
URL = "https://avrasya.edu.tr/duyurular/"
LAST_ANNOUNCEMENT_FILE = "last_announcement.txt"
SUBSCRIBERS_FILE = "subscribers.txt"
LOG_FILE = "bot.log"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
}

# Loglama ayarları
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO,
    handlers=[
        logging.FileHandler(LOG_FILE, encoding='utf-8'),
        logging.StreamHandler()
    ]
)

# Global Bot Application Reference
bot_app = None
loop = None

# --- Flask Web Sunucusu ---
app = Flask(__name__)

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="tr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Bot Yönetim Paneli</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 20px; background-color: #f4f4f9; }
        .container { max-width: 800px; margin: 0 auto; background: white; padding: 20px; border-radius: 8px; box-shadow: 0 0 10px rgba(0,0,0,0.1); }
        h1, h2 { color: #333; }
        form { margin-bottom: 20px; }
        label { display: block; margin-top: 10px; font-weight: bold; }
        input[type="text"], textarea { width: 100%; padding: 8px; margin-top: 5px; border: 1px solid #ddd; border-radius: 4px; box-sizing: border-box; }
        button { margin-top: 10px; padding: 10px 20px; background-color: #28a745; color: white; border: none; border-radius: 4px; cursor: pointer; }
        button:hover { background-color: #218838; }
        .log-container { background: #333; color: #0f0; padding: 15px; border-radius: 4px; height: 300px; overflow-y: scroll; font-family: monospace; font-size: 12px; }
        .status { padding: 10px; margin-bottom: 20px; border-radius: 4px; }
        .success { background-color: #d4edda; color: #155724; }
        .error { background-color: #f8d7da; color: #721c24; }
    </style>
</head>
<body>
    <div class="container">
        <h1>Bot Yönetim Paneli</h1>
        
        {% if message %}
            <div class="status {{ status_class }}">
                {{ message }}
            </div>
        {% endif %}

        <h2>📢 Manuel Duyuru Gönder</h2>
        <form action="/send" method="post">
            <label for="title">Başlık:</label>
            <input type="text" id="title" name="title" required placeholder="Örn: Final Sınav Takvimi">
            
            <label for="content">İçerik:</label>
            <textarea id="content" name="content" rows="4" required placeholder="Duyuru metni..."></textarea>
            
            <label for="link">Link (Opsiyonel):</label>
            <input type="text" id="link" name="link" placeholder="https://...">
            
            <button type="submit">Gönder</button>
        </form>

        <h2>📜 Sistem Logları (Son 50 Satır)</h2>
        <div class="log-container">
            <pre>{{ logs }}</pre>
        </div>
        <div style="margin-top: 10px; text-align: right;">
            <a href="/" style="text-decoration: none; color: #007bff;">Yenile</a>
        </div>
    </div>
</body>
</html>
"""

@app.route('/')
def index():
    logs = ""
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            logs = "".join(lines[-50:]) # Son 50 satır
    return render_template_string(HTML_TEMPLATE, logs=logs)

@app.route('/send', methods=['POST'])
def send_announcement():
    title = request.form.get('title')
    content = request.form.get('content')
    link = request.form.get('link') or "Link yok"
    
    if not title or not content:
        return render_template_string(HTML_TEMPLATE, message="Hata: Başlık ve içerik zorunludur.", status_class="error", logs="Logları görmek için ana sayfaya dönün.")

    message_text = f"📢 **{title}**\n\n{content}\n\n🔗 {link}"
    
    try:
        # Ana döngüde asenkron fonksiyonu çalıştır
        if bot_app and loop:
            asyncio.run_coroutine_threadsafe(broadcast_to_all(bot_app.bot, message_text), loop)
            
            # Eğer link varsa ve geçerliyse, son duyuru olarak kaydet (tekrarı önlemek için)
            if link and link.startswith("http"):
                 save_last_announcement(link)
                 
            msg = "Duyuru başarıyla kuyruğa eklendi ve gönderiliyor."
            status = "success"
        else:
            msg = "Bot henüz hazır değil veya döngü hatası."
            status = "error"
            logging.error("Bot app veya loop hazır değil.")
    except Exception as e:
        msg = f"Hata oluştu: {str(e)}"
        status = "error"
        logging.error(f"Manuel gönderim hatası: {e}")

    # Logları tekrar oku
    logs = ""
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            logs = "".join(lines[-50:])

    return render_template_string(HTML_TEMPLATE, message=msg, status_class=status, logs=logs)

def run_flask():
    port = int(os.environ.get("PORT", 5000))
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)

# --- Yardımcı Fonksiyonlar: Abonelik Yönetimi ---
def get_subscribers():
    """Dosyadan abone listesini okur ve bir set (küme) olarak döndürür."""
    subscribers = set()
    # Varsayılan olarak hedef chat'i ekle
    if TARGET_CHAT_ID:
        subscribers.add(str(TARGET_CHAT_ID))
        
    if os.path.exists(SUBSCRIBERS_FILE):
        with open(SUBSCRIBERS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                chat_id = line.strip()
                if chat_id:
                    subscribers.add(chat_id)
    return subscribers

def add_subscriber(chat_id):
    """Yeni bir kullanıcıyı abone listesine ekler."""
    subscribers = get_subscribers()
    chat_id = str(chat_id)
    
    if chat_id not in subscribers:
        with open(SUBSCRIBERS_FILE, "a", encoding="utf-8") as f:
            f.write(f"{chat_id}\n")
        logging.info(f"Yeni abone eklendi: {chat_id}")
        return True
    return False

# --- Yardımcı Fonksiyonlar: Duyuru Çekme ---
def get_latest_announcement():
    try:
        response = requests.get(URL, headers=HEADERS)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')
        
        title_element = soup.find('h3', class_='gdlr-core-blog-title')
        
        if title_element and title_element.find('a'):
            link_element = title_element.find('a')
            title = link_element.get_text(strip=True)
            link = link_element['href']
            return title, link
        else:
            return None
    except Exception as e:
        logging.error(f"Duyuru çekme hatası: {e}")
        return None

def get_announcement_content(link):
    try:
        response = requests.get(link, headers=HEADERS)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, 'html.parser')
        
        content_container = soup.find('div', class_='kingster-content-container')
        
        if content_container:
            text = content_container.get_text(separator="\n\n", strip=True)
            return text
        else:
            return "İçerik detayları alınamadı. Lütfen linke tıklayınız."
    except Exception as e:
        logging.error(f"İçerik çekme hatası: {e}")
        return "İçerik yüklenirken bir hata oluştu."

def save_last_announcement(link):
    with open(LAST_ANNOUNCEMENT_FILE, "w", encoding="utf-8") as f:
        f.write(link)

def load_last_announcement():
    if os.path.exists(LAST_ANNOUNCEMENT_FILE):
        with open(LAST_ANNOUNCEMENT_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    return None

def format_message(title, link, content):
    MAX_LENGTH = 3500 
    if len(content) > MAX_LENGTH:
        content = content[:MAX_LENGTH] + "...\n(Devamı için linke tıklayınız)"
    return f"📢 **{title}**\n\n{content}\n\n🔗 {link}"

# --- Toplu Gönderim Fonksiyonu ---
async def broadcast_to_all(bot, message: str):
    subscribers = get_subscribers()
    logging.info(f"Toplu gönderim başlatılıyor. Hedef kitle: {len(subscribers)} kişi.")
    success_count = 0
    sent_chat_ids = set()
    for chat_id in subscribers:
        try:
            sent_msg = await bot.send_message(chat_id=chat_id, text=message)
            if sent_msg.chat and sent_msg.chat.id in sent_chat_ids:
                continue
            sent_chat_ids.add(sent_msg.chat.id)
            success_count += 1
        except Exception as e:
            logging.error(f"Mesaj gönderilemedi ({chat_id}): {e}")
    logging.info(f"Toplu gönderim tamamlandı. Başarılı: {success_count}/{len(subscribers)}")

# --- Handler Fonksiyonları ---
async def check_for_new_announcements(context: ContextTypes.DEFAULT_TYPE):
    latest = get_latest_announcement()
    if not latest:
        return

    title, link = latest
    last_saved_link = load_last_announcement()

    if link != last_saved_link:
        logging.info(f"Yeni duyuru tespit edildi: {title}")
        content = get_announcement_content(link)
        message = format_message(title, link, content)
        
        # TÜM ABONELERE GÖNDER
        await broadcast_to_all(context.bot, message)
        
        save_last_announcement(link)
    else:
        logging.info("Yeni duyuru yok.")

async def guncel_duyuru(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Komutu kullanan kişiyi de listeye ekleyelim (garanti olsun)
    add_subscriber(update.effective_chat.id)
    
    await update.message.reply_text("En güncel duyuru ve içeriği kontrol ediliyor...")
    
    latest = get_latest_announcement()
    if latest:
        title, link = latest
        content = get_announcement_content(link)
        message = format_message(title, link, content)
        try:
            await update.message.reply_text(message)
        except Exception as e:
            await update.message.reply_text(f"Duyuru gönderilemedi: {link}")
    else:
        await update.message.reply_text("Duyurular şu anda alınamıyor.")

async def handle_admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    text = update.message.text
    
    if not text:
        return

    # Kullanıcı adı kontrolü (büyük/küçük harf duyarsız)
    if user.username and user.username.lower() == ADMIN_USERNAME.lower():
        broadcast_message = f"📢 **YÖNETİCİ DUYURUSU**\n\n{text}"
        
        # Gönderen kişiye bilgi ver
        await update.message.reply_text("⏳ Duyuru tüm kullanıcılara gönderiliyor...")
        
        # TÜM ABONELERE GÖNDER
        await broadcast_to_all(context.bot, broadcast_message)
        
        await update.message.reply_text("✅ Duyuru gönderimi tamamlandı.")
    else:
        # Yönetici olmayanlar için bilgilendirme
        logging.info(f"Yetkisiz mesaj denemesi: {user.first_name} (@{user.username}) - {text}")
        await update.message.reply_text("⛔ Bu özellik sadece yöneticiler içindir.")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Kullanıcıyı kaydet
    user_id = update.effective_chat.id
    is_new = add_subscriber(user_id)
    
    welcome_msg = (
        "Merhaba! Ben Avrasya Üniversitesi Duyuru Botuyum.\n"
        "Artık yeni duyurular size otomatik olarak iletilecektir.\n\n"
        "/guncelduyuru komutu ile manuel sorgulama yapabilirsiniz."
    )
    
    if is_new:
        logging.info(f"Yeni kullanıcı sisteme dahil oldu: {user_id}")
        
    await update.message.reply_text(welcome_msg)

if __name__ == '__main__':
    # Flask sunucusunu ayrı bir thread'de başlat
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    logging.info("Web paneli başlatıldı.")

    # Başlangıçta son duyuruyu kaydet
    if not load_last_announcement():
        initial_latest = get_latest_announcement()
        if initial_latest:
            save_last_announcement(initial_latest[1])

    # Grup ID'sini normalize et ve dosyada yoksa ekle
    try:
        if GROUP_CHAT_ID and GROUP_CHAT_ID.startswith("@"):
            resp = requests.get(f"https://api.telegram.org/bot{TOKEN}/getChat", params={"chat_id": GROUP_CHAT_ID}, timeout=10)
            data = resp.json()
            if data.get("ok") and "result" in data and "id" in data["result"]:
                gid = str(data["result"]["id"])
                add_subscriber(gid)
    except Exception as e:
        logging.error(f"Grup ID çözümleme hatası: {e}")

    bot_app = ApplicationBuilder().token(TOKEN).build()
    
    bot_app.add_handler(CommandHandler('start', start))
    bot_app.add_handler(CommandHandler('guncelduyuru', guncel_duyuru))
    bot_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_message))
    
    job_queue = bot_app.job_queue
    job_queue.run_repeating(check_for_new_announcements, interval=300, first=10)
    
    print("Bot ve Web Paneli çalışıyor...")
    
    # Event loop'u yakala
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    
    # Botu polling ile çalıştır ama loop'u koru
    # Application.run_polling() kendi loop'unu yönetir, bu yüzden loop değişkenini global set etmek
    # thread-safe çağrılar için yeterli olmayabilir. run_polling içinde loop'u yakalamak zordur.
    # Ancak ApplicationBuilder varsayılan olarak yeni bir loop oluşturmazsa mevcut olanı kullanır.
    # Yine de en güvenlisi:
    
    # run_polling() bloklar. Bu yüzden loop'u başlatmadan önce global loop'u set edemeyiz çünkü run_polling yeni loop oluşturabilir.
    # Çözüm: Bot başlatıldıktan sonra loop'u almak zor.
    # Alternatif: run_polling yerine manuel update döngüsü.
    # Veya: python-telegram-bot'un async context'inde loop zaten var.
    
    # Basit çözüm:
    # run_polling() kullanınca loop'u dışarıdan almak zordur.
    # Ancak threadsafe çağrılar için o anki loop'a ihtiyacımız var.
    
    # workaround: bot_app.run_polling() yerine:
    loop = asyncio.get_event_loop()
    bot_app.run_polling()
