import os
import time
import threading
import re
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters, ContextTypes
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
import queue

# ===================== CONFIG =====================
BOT_TOKEN = os.getenv('BOT_TOKEN')
ALLOWED_USER_IDS = [5911350396]  # ← আপনার ID

# Global variables
checking_in_progress = {}
results = {}
data_lock = threading.Lock()
MAX_NUMBERS = 50

# ⚙️ CONCURRENT THREADS - এখানে পরিবর্তন করুন!
CONCURRENT_THREADS = 3  # একসাথে 3টি নম্বর চেক করবে (1-5 এর মধ্যে সেট করুন)

# ===================== VALIDATION =====================
def validate_number(num):
    """যেকোনো ফোন নম্বর ভ্যালিডেট করুন (সব দেশ)"""
    num_cleaned = re.sub(r'[^\d]', '', num)
    if len(num_cleaned) >= 9 and len(num_cleaned) <= 15:
        return True
    return False

# ===================== CHECKER FUNCTIONS =====================
def get_chrome_options():
    o = Options()
    o.add_argument("--headless=new")
    o.add_argument("--disable-blink-features=AutomationControlled")
    o.add_argument("--no-sandbox")
    o.add_argument("--disable-dev-shm-usage")
    o.add_argument("--disable-gpu")
    o.add_argument("--log-level=3")
    o.add_argument("user-agent=Mozilla/5.0 (Linux; Android 10; SM-G960U) AppleWebKit/537.36")
    
    prefs = {
        "profile.managed_default_content_settings.images": 2,
        "profile.default_content_setting_values.notifications": 2
    }
    o.add_experimental_option("prefs", prefs)
    o.add_experimental_option("excludeSwitches", ["enable-automation"])
    o.add_experimental_option("useAutomationExtension", False)
    
    return o

def check_single_number(driver, num):
    """ফেসবুকে একাউন্ট আছে কিনা চেক করুন"""
    try:
        driver.get("https://m.facebook.com/login/identify/")
        wait = WebDriverWait(driver, 10)

        input_box = wait.until(EC.presence_of_element_located(
            (By.XPATH, "//input[@name='email'] | //input[@type='text']")
        ))
        input_box.clear()
        input_box.send_keys(str(num))
        input_box.send_keys(Keys.ENTER)
        
        try:
            WebDriverWait(driver, 5).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )
        except:
            pass
        
        time.sleep(2)

        src = driver.page_source.lower()
        current_url = driver.current_url.lower()

        not_found_keywords = [
            "no search results",
            "no account matched",
            "couldn't find your account",
            "didn't match any account",
            "create new account"
        ]
        
        is_not_found = any(keyword in src for keyword in not_found_keywords)
                
        if is_not_found and "recover" not in current_url:
            driver.delete_all_cookies()
            return "not_found"

        found_keywords = [
            "choose your account", "sms", "get code", "send code", 
            "try another way", "log in", "enter password"
        ]
        
        if "recover" in current_url or "checkpoint" in current_url or any(x in src for x in found_keywords):
            driver.delete_all_cookies()
            return "found"
        else:
            driver.delete_all_cookies()
            return "error"

    except Exception as e:
        print(f"Error checking {num}: {str(e)[:50]}")
        return "error"

def worker_thread(user_id, number_queue, context):
    """প্রতিটি থ্রেড এই ফাংশন চালায়"""
    driver = None
    
    try:
        driver_path = ChromeDriverManager().install()
        service = Service(driver_path)
        driver = webdriver.Chrome(service=service, options=get_chrome_options())
        driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        
        while True:
            # চেক করুন চেকিং বন্ধ করা হয়েছে কিনা
            with data_lock:
                if not checking_in_progress.get(user_id, False):
                    break
            
            try:
                # Queue থেকে নম্বর নিন (timeout ১ সেকেন্ড)
                num, idx = number_queue.get(timeout=1)
            except queue.Empty:
                # Queue খালি এবং সময় শেষ
                break
            
            try:
                result = check_single_number(driver, num)
                
                with data_lock:
                    results[user_id]["checked"] += 1
                    
                    if result == "found":
                        results[user_id]["found"].append(num)
                    elif result == "not_found":
                        results[user_id]["not_found"].append(num)
                    else:
                        results[user_id]["errors"].append(num)
                    
                    # প্রতি ১০ নম্বরে আপডেট পাঠান
                    if results[user_id]["checked"] % 10 == 0:
                        r = results[user_id]
                        try:
                            context.application.create_task(
                                context.bot.send_message(
                                    chat_id=user_id,
                                    text=f"⏳ অগ্রগতি: {r['checked']}/{r['total']}\n✅ খুঁজে পাওয়া: {len(r['found'])}"
                                )
                            )
                        except:
                            pass
                
            except Exception as e:
                print(f"Error on number {num}: {str(e)[:50]}")
                with data_lock:
                    results[user_id]["errors"].append(num)
                    results[user_id]["checked"] += 1
            
            # Queue টাস্ক সম্পন্ন করুন
            number_queue.task_done()
            
            time.sleep(1)  # থ্রেডগুলির মধ্যে ছোট বিলম্ব
        
    except Exception as e:
        print(f"Worker thread error: {str(e)}")
    
    finally:
        if driver:
            try:
                driver.quit()
            except:
                pass

def process_numbers(user_id, numbers, context):
    """মূল থ্রেড - কাজগুলি বিতরণ করুন"""
    
    with data_lock:
        results[user_id] = {
            "total": len(numbers),
            "checked": 0,
            "found": [],
            "not_found": [],
            "errors": []
        }
    
    try:
        # নম্বরগুলি Queue এ রাখুন
        number_queue = queue.Queue()
        for idx, num in enumerate(numbers, 1):
            number_queue.put((num, idx))
        
        # Worker threads শুরু করুন
        threads = []
        for i in range(min(CONCURRENT_THREADS, len(numbers))):
            t = threading.Thread(
                target=worker_thread,
                args=(user_id, number_queue, context)
            )
            t.daemon = True
            t.start()
            threads.append(t)
        
        # সব threads শেষ হওয়ার জন্য অপেক্ষা করুন
        for t in threads:
            t.join(timeout=600)  # ১০ মিনিটের বেশি নয়
        
        # চূড়ান্ত ফলাফল পাঠান
        try:
            with data_lock:
                r = results[user_id]
            
            final_text = f"""
✅ **চেকিং সম্পূর্ণ হয়েছে!**

📊 **ফলাফল:**
• মোট নম্বর: {r['total']}
• চেক করা: {r['checked']}
• ✅ একাউন্ট আছে: {len(r['found'])}
• ❌ একাউন্ট নেই: {len(r['not_found'])}
• ⚠️ ত্রুটি: {len(r['errors'])}
"""
            
            context.application.create_task(
                context.bot.send_message(
                    chat_id=user_id,
                    text=final_text,
                    parse_mode="Markdown"
                )
            )
            
            # খুঁজে পাওয়া একাউন্টের তালিকা পাঠান
            if r['found']:
                found_text = "✅ **একাউন্ট আছে এই নম্বরগুলিতে:**\n\n"
                for i, num in enumerate(r['found'], 1):
                    found_text += f"{i}. {num}\n"
                
                context.application.create_task(
                    context.bot.send_message(
                        chat_id=user_id,
                        text=found_text,
                        parse_mode="Markdown"
                    )
                )
            else:
                context.application.create_task(
                    context.bot.send_message(
                        chat_id=user_id,
                        text="❌ কোনো একাউন্ট খুঁজে পাওয়া যায়নি!"
                    )
                )
        except:
            pass
        
    except Exception as e:
        print(f"Critical error: {str(e)}")
        try:
            context.application.create_task(
                context.bot.send_message(
                    chat_id=user_id,
                    text=f"❌ ত্রুটি: {str(e)[:100]}"
                )
            )
        except:
            pass
            
    finally:
        with data_lock:
            checking_in_progress[user_id] = False

# ===================== BOT HANDLERS =====================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """স্টার্ট কমান্ড"""
    user = update.effective_user
    
    if ALLOWED_USER_IDS and user.id not in ALLOWED_USER_IDS:
        await update.message.reply_text("❌ এটি একটি প্রাইভেট বট!")
        return
    
    welcome_text = f"""
👋 **স্বাগতম {user.first_name}!**

🔍 **Facebook একাউন্ট চেকার বট**

📱 **কি করে:**
আপনি যে নম্বরগুলি দিবেন, বট চেক করবে Facebook এ সেই নম্বরের একাউন্ট আছে কিনা

✅ একাউন্ট আছে
❌ একাউন্ট নেই

💡 **ব্যবহার:**
1. নম্বর পাঠান (একটি নম্বর একটি লাইনে)
2. বট চেক করবে
3. ফলাফল পাবেন

⚡ **দ্রুত চেকিং:** একসাথে {CONCURRENT_THREADS} নম্বর চেক করে

📋 **কমান্ড:**
/start - এই বার্তা
/status - অগ্রগতি দেখুন
/stop - চেকিং বন্ধ করুন

⚠️ **সীমা:** একবারে সর্বোচ্চ {MAX_NUMBERS} নম্বর

🚀 শুরু করতে নম্বর পাঠান!
"""
    
    keyboard = [
        [InlineKeyboardButton("📖 সাহায্য", callback_data="help")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=reply_markup
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """আসা নম্বরগুলি হ্যান্ডেল করুন"""
    user_id = update.effective_user.id
    
    if ALLOWED_USER_IDS and user_id not in ALLOWED_USER_IDS:
        return
    
    with data_lock:
        if checking_in_progress.get(user_id, False):
            await update.message.reply_text(
                "⚠️ ইতিমধ্যে চেকিং চলছে! /stop ব্যবহার করুন।"
            )
            return
    
    text = update.message.text.strip()
    numbers = [
        line.strip() for line in text.split('\n') 
        if line.strip() and validate_number(line.strip())
    ]
    
    if not numbers:
        await update.message.reply_text(
            "❌ কোনো বৈধ নম্বর পাওয়া যায়নি!\n\n"
            "📱 নম্বর পাঠান: একটি নম্বর একটি লাইনে"
        )
        return
    
    if len(numbers) > MAX_NUMBERS:
        await update.message.reply_text(
            f"❌ অনেক বেশি নম্বর!\n\n"
            f"• সর্বোচ্চ: {MAX_NUMBERS} নম্বর\n"
            f"• আপনি পাঠিয়েছেন: {len(numbers)} নম্বর"
        )
        return
    
    with data_lock:
        checking_in_progress[user_id] = True
    
    # সময়ের অনুমান (CONCURRENT_THREADS এর উপর ভিত্তি করে)
    estimated_time = max(3, (len(numbers) * 5) // CONCURRENT_THREADS)
    
    await update.message.reply_text(
        f"🚀 **চেকিং শুরু হচ্ছে...**\n\n"
        f"📊 নম্বর: {len(numbers)}\n"
        f"⚡ একসাথে: {CONCURRENT_THREADS} থ্রেড\n"
        f"⏳ আনুমানিক সময়: ~{estimated_time} সেকেন্ড\n\n"
        f"প্রতি ১০ নম্বরে আপডেট পাবেন",
        parse_mode="Markdown"
    )
    
    thread = threading.Thread(
        target=process_numbers, 
        args=(user_id, numbers, context)
    )
    thread.daemon = True
    thread.start()

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """স্ট্যাটাস চেক করুন"""
    user_id = update.effective_user.id
    
    if ALLOWED_USER_IDS and user_id not in ALLOWED_USER_IDS:
        return
    
    with data_lock:
        is_checking = checking_in_progress.get(user_id, False)
        user_results = results.get(user_id)
    
    if not is_checking:
        if user_results:
            r = user_results
            
            status_text = f"""
✅ **চেকিং সম্পূর্ণ!**

📊 **ফলাফল:**
• মোট: {r['total']}
• চেক করা: {r['checked']}
• ✅ একাউন্ট আছে: {len(r['found'])}
• ❌ একাউন্ট নেই: {len(r['not_found'])}
• ⚠️ ত্রুটি: {len(r['errors'])}
"""
            
            await update.message.reply_text(status_text, parse_mode="Markdown")
            
            if r['found']:
                found_text = "✅ **একাউন্ট আছে:**\n\n"
                for i, num in enumerate(r['found'], 1):
                    found_text += f"{i}. {num}\n"
                await update.message.reply_text(found_text, parse_mode="Markdown")
            
            with data_lock:
                if user_id in results:
                    del results[user_id]
                    
        else:
            await update.message.reply_text("ℹ️ কোনো চেকিং নেই। নম্বর পাঠান!")
    else:
        if user_results:
            r = user_results
            progress_percent = (r['checked'] / r['total']) * 100 if r['total'] > 0 else 0
            
            status_text = f"""
⏳ **চেকিং চলছে...**

📊 **অগ্রগতি:** {r['checked']}/{r['total']} ({progress_percent:.1f}%)

✅ একাউন্ট আছে: {len(r['found'])}
❌ একাউন্ট নেই: {len(r['not_found'])}
⚠️ ত্রুটি: {len(r['errors'])}
"""
            await update.message.reply_text(status_text, parse_mode="Markdown")

async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """চেকিং বন্ধ করুন"""
    user_id = update.effective_user.id
    
    if ALLOWED_USER_IDS and user_id not in ALLOWED_USER_IDS:
        return
    
    with data_lock:
        if checking_in_progress.get(user_id, False):
            checking_in_progress[user_id] = False
            await update.message.reply_text("🛑 বন্ধ হচ্ছে...")
        else:
            await update.message.reply_text("ℹ️ কোনো চেকিং নেই!")

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """বাটন ক্লিক হ্যান্ডেল করুন"""
    query = update.callback_query
    await query.answer()
    
    if query.data == "help":
        help_text = f"""
📖 **কিভাবে ব্যবহার করবেন:**

1️⃣ **নম্বর পাঠান:**

01712345678
9123456789
+880 171 2345 678
2025551234

2️⃣ **বট চেক করবে:**
প্রতিটি নম্বরে Facebook একাউন্ট আছে কিনা

3️⃣ **ফলাফল:**
✅ একাউন্ট আছে
❌ একাউন্ট নেই

⚡ **দ্রুত চেকিং:**
• একসাথে {CONCURRENT_THREADS} নম্বর চেক করে
• ১০০ নম্বর = প্রায় {max(3, (100 * 5) // CONCURRENT_THREADS)} সেকেন্ড

📱 **সব ধরনের নম্বর সাপোর্ট করে:**
✓ ৯+ ডিজিট যেকোনো নম্বর
✓ স্পেস, ড্যাশ, + অপসারণ করা হয়
"""
        await query.edit_message_text(help_text, parse_mode="Markdown")

# ===================== MAIN =====================
def main():
    if not BOT_TOKEN:
        print("❌ BOT_TOKEN সেট করা হয়নি!")
        print("GitHub Secret এ 'BOT_TOKEN' যোগ করুন")
        return
    
    print("🤖 বট শুরু হচ্ছে...")
    print(f"📱 বট টোকেন: {BOT_TOKEN[:20]}...")
    print(f"👥 অনুমোদিত ব্যবহারকারী: {ALLOWED_USER_IDS}")
    print(f"📊 সর্বোচ্চ নম্বর: {MAX_NUMBERS}")
    print(f"⚡ Concurrent Threads: {CONCURRENT_THREADS}")
    print(f"⏱️ ১০০ নম্বর সময়: ~{max(3, (100 * 5) // CONCURRENT_THREADS)} সেকেন্ড")
    
    application = Application.builder().token(BOT_TOKEN).build()
    
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("status", status))
    application.add_handler(CommandHandler("stop", stop))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    application.add_handler(CallbackQueryHandler(button_handler))
    
    print("✅ বট চলছে! Ctrl+C দিয়ে বন্ধ করুন।\n")
    
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
