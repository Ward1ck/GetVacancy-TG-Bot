import requests
import datetime
import sqlite3
import time
import os
import re
import threading

from dotenv import load_dotenv

load_dotenv()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "1800"))

# Флаг режима работы: True = бот работает, False = бот на паузе
is_running = True

# Хранит последний обработанный update_id от Telegram
last_update_id = 0

# ---------------- DATABASE ----------------

conn = sqlite3.connect("jobs.db")
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS jobs(
url TEXT PRIMARY KEY,
title TEXT,
score REAL,
sent INTEGER,
created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
""")

conn.commit()


def job_seen(url):

    cursor.execute("SELECT url FROM jobs WHERE url=?", (url,))
    return cursor.fetchone() is not None


def save_job(url, title, score, sent):

    cursor.execute(
        """
        INSERT OR IGNORE INTO jobs(url,title,score,sent)
        VALUES(?,?,?,?)
        """,
        (url, title, score, sent)
    )

    conn.commit()


# ---------------- TELEGRAM ----------------

def commands_listener():
    """Слушает команды /stop и /start в отдельном потоке (long-polling)."""
    global is_running, last_update_id

    print("Обработчик команд запущен.")

    while True:
        try:
            response = requests.get(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates",
                params={"offset": last_update_id + 1, "timeout": 30},
                timeout=40
            )
            updates = response.json().get("result", [])

            for update in updates:
                last_update_id = update["update_id"]

                message = update.get("message", {})
                text = message.get("text", "").strip().lower()
                chat_id = str(message.get("chat", {}).get("id", ""))

                if chat_id != TELEGRAM_CHAT_ID:
                    continue

                if text == "/stop":
                    is_running = False
                    print("\nБот остановлен командой /stop")
                    requests.post(
                        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                        json={"chat_id": TELEGRAM_CHAT_ID, "text": "⏸ Бот остановлен. Напиши /start чтобы возобновить."}
                    )

                elif text == "/start":
                    is_running = True
                    print("\nБот запущен командой /start")
                    requests.post(
                        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                        json={"chat_id": TELEGRAM_CHAT_ID, "text": "▶️ Бот запущен! Начинаю поиск вакансий."}
                    )

                elif text == "/random":
                    print("\nБот отправляет 5 случайных вакансий командой /random")
                    try:
                        local_conn = sqlite3.connect("jobs.db")
                        local_cursor = local_conn.cursor()
                        local_cursor.execute("SELECT title, url, score FROM jobs WHERE score >= 0.5 ORDER BY RANDOM() LIMIT 5")
                        random_jobs = local_cursor.fetchall()
                        local_conn.close()
                        
                        if random_jobs:
                            msg_text = "🎲 <b>5 случайных вакансий (score >= 0.5):</b>\n\n"
                            for idx, (j_title, j_url, j_score) in enumerate(random_jobs, 1):
                                msg_text += f"{idx}. <a href='{j_url}'>{j_title}</a> (Score: {j_score})\n\n"
                        else:
                            msg_text = "🤷‍♂️ Подходящих вакансий пока нет в базе."
                            
                        requests.post(
                            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                            json={
                                "chat_id": TELEGRAM_CHAT_ID, 
                                "text": msg_text, 
                                "parse_mode": "HTML",
                                "disable_web_page_preview": True
                            }
                        )
                    except Exception as e:
                        print("Ошибка БД при выполнении /random:", e)

        except Exception as e:
            print("Ошибка обработчика команд:", e)
            time.sleep(5)


def send_telegram(title, url, score, proposal):

    if url:
        title_line = f'<a href="{url}">{title}</a>'
    else:
        title_line = title

    message = f"""
🔥 <b>Найдена вакансия</b>

{title_line}

Оценка: {score}

<pre>{proposal}</pre>
"""

    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "parse_mode": "HTML"
        }
    )


# ---------------- LLM ----------------

def ask_llm(prompt):

    try:

        response = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                "Content-Type": "application/json"
            },
            json={
                "model": "deepseek/deepseek-chat",
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "max_tokens": 200
            },
            timeout=30
        )

        data = response.json()

        if "choices" not in data:
            print("LLM ERROR:", data)
            return "0"

        return data["choices"][0]["message"]["content"]

    except Exception as e:
        print("LLM request error:", e)
        return "0"


# ---------------- HH API ----------------

def get_hh_jobs():

    jobs = []

    queries = [
        "junior developer",
        "backend разработчик",
        "python разработчик",
        "php разработчик",
        "c# разработчик",
        "программист стажер"
    ]

    experiences = [
        "noExperience",
        "between1And3"
    ]

    for q in queries:

        for exp in experiences:

            try:

                url = f"https://api.hh.ru/vacancies?text={q}&experience={exp}&area=1&per_page=50"

                data = requests.get(url, timeout=10).json()

                for item in data["items"]:

                    title = item["name"]
                    link = item["alternate_url"]

                    description = ""

                    snippet = item.get("snippet")

                    if snippet:

                        description = (
                            (snippet.get("requirement") or "") +
                            (snippet.get("responsibility") or "")
                        )

                    jobs.append({
                        "title": title,
                        "description": description,
                        "url": link
                    })

            except:
                pass

    return jobs


# ---------------- FILTER SETTINGS ----------------

it_keywords = [
    "developer",
    "разработчик",
    "backend",
    "software",
    "engineer",
    "программист"
]

bad_levels = [
    "middle",
    "senior",
    "lead",
    "architect",
    "1с",
    "1c"
]


# ---------------- AGENT ----------------

def run_agent():

    jobs = get_hh_jobs()

    print("Найдено вакансий:", len(jobs))

    for i, job in enumerate(jobs, 1):

        title = job["title"]
        description = job["description"][:800]
        url = job["url"]

        print(f"\n[{datetime.datetime.now().strftime('%H:%M:%S')}][{i}/{len(jobs)}] Проверяем:", title)

        if job_seen(url):

            print("SKIP: уже обработана")
            continue


        text = (title + description).lower()


        if not any(k in text for k in it_keywords):

            print("SKIP: не IT вакансия")

            save_job(url, title, 0, 0)

            continue


        if any(bad in text for bad in bad_levels):

            print("SKIP: уровень выше junior")

            save_job(url, title, 0, 0)

            continue


        print("Отправляем вакансию в LLM...")


        score_prompt = f"""
Оцени подходит ли вакансия студенту 3 курса IT направления.

Навыки кандидата:

Python
PHP
C#
HTML
CSS
SQL

Опыт: нет.

1 = идеально подходит
0.5 = возможно подходит
0 = не подходит

Ответь только числом.

Вакансия:
{title}

Описание:
{description}
"""


        score_raw = ask_llm(score_prompt)

        print("LLM raw answer:", score_raw)


        match = re.search(r"\d+(\.\d+)?", score_raw)

        if match:
            score = float(match.group())
        else:
            score = 0


        print("Score:", score)


        if score < 0.5:

            print("SKIP: низкий score")

            save_job(url, title, score, 0)

            continue


        print("Подходящая вакансия!")


        proposal_prompt = f"""
Напиши короткий отклик на вакансию.

Кандидат:
студент 3 курса IT.

Навыки:
Python
PHP
C#
HTML
CSS
SQL

60-80 слов.

Вакансия:
{title}
"""


        proposal = ask_llm(proposal_prompt)


        send_telegram(title, url, score, proposal)

        save_job(url, title, score, 1)


# ---------------- LOOP ----------------

# Запускаем обработчик команд в отдельном потоке
listener = threading.Thread(target=commands_listener, daemon=True)
listener.start()

while True:

    if not is_running:
        print("Бот на паузе. Ожидаю команду /start...")
        time.sleep(5)
        continue

    print("\nПоиск вакансий...\n")

    try:
        run_agent()
    except Exception as e:
        print("Ошибка:", e)

    print(f"\nОжидание следующего поиска ({CHECK_INTERVAL // 60} мин)...\n")

    # Ждём CHECK_INTERVAL секунд мелкими шагами чтобы реагировать на /stop
    elapsed = 0
    while elapsed < CHECK_INTERVAL:
        time.sleep(5)
        elapsed += 5
        if not is_running:
            print("Бот остановлен во время ожидания.")
            break
