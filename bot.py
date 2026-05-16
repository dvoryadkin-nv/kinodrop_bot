import os
import json
import random
import sqlite3
import traceback
import requests
from dotenv import load_dotenv
from openai import OpenAI

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
TMDB_API_KEY = os.getenv("TMDB_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

openai_client = OpenAI(api_key=OPENAI_API_KEY)

conn = sqlite3.connect("movies.db", check_same_thread=False)
cursor = conn.cursor()


# -----------------------
# DATABASE
# -----------------------

cursor.execute("""
CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER,
    title TEXT,
    year TEXT,
    tmdb_rating REAL,
    user_rating TEXT,
    genres TEXT,
    cast TEXT,
    overview TEXT,
    poster_path TEXT,
    status TEXT DEFAULT 'new'
)
""")
conn.commit()


def ensure_columns():
    columns = [row[1] for row in cursor.execute("PRAGMA table_info(movies)").fetchall()]
    needed = {
        "tmdb_id": "INTEGER",
        "tmdb_rating": "REAL",
        "user_rating": "TEXT",
        "genres": "TEXT",
        "cast": "TEXT",
        "poster_path": "TEXT",
        "status": "TEXT DEFAULT 'new'",
    }

    for name, column_type in needed.items():
        if name not in columns:
            cursor.execute(f"ALTER TABLE movies ADD COLUMN {name} {column_type}")

    conn.commit()


ensure_columns()


# -----------------------
# KEYBOARDS
# -----------------------

def main_menu():
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("➕ Добавить фильм"), KeyboardButton("🎲 Случайный фильм")],
            [KeyboardButton("📃 Непросмотренные"), KeyboardButton("✅ Просмотренные")],
            [KeyboardButton("🧠 Умный совет"), KeyboardButton("⚙️ Управление")],
        ],
        resize_keyboard=True,
    )


def movie_keyboard(movie_id, status="new"):
    if status == "new":
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Понравился", callback_data=f"watched:ok:{movie_id}"),
                InlineKeyboardButton("❤️ Шедевр", callback_data=f"watched:masterpiece:{movie_id}"),
            ],
            [
                InlineKeyboardButton("👎 Не понравился", callback_data=f"watched:bad:{movie_id}"),
                InlineKeyboardButton("🗑 Удалить", callback_data=f"delete_ask:{movie_id}"),
            ],
        ])

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("↩️ Вернуть в список", callback_data=f"return:{movie_id}"),
            InlineKeyboardButton("🗑 Удалить", callback_data=f"delete_ask:{movie_id}"),
        ],
    ])


def delete_confirm_keyboard(movie_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Да, удалить", callback_data=f"delete_yes:{movie_id}"),
            InlineKeyboardButton("Отмена", callback_data="delete_no"),
        ]
    ])


def movies_list_keyboard(rows, prefix="show"):
    buttons = []

    for movie_id, title, year, extra in rows:
        label = f"🎬 {title} ({year})"
        if extra:
            label += f" · {extra}"

        buttons.append([InlineKeyboardButton(label[:60], callback_data=f"{prefix}:{movie_id}")])

    return InlineKeyboardMarkup(buttons)


# -----------------------
# TMDB
# -----------------------

def tmdb_get(path, params=None):
    if params is None:
        params = {}

    params["api_key"] = TMDB_API_KEY
    params["language"] = "ru-RU"

    url = f"https://api.themoviedb.org/3{path}"
    response = requests.get(url, params=params, timeout=15)
    return response.json()


def get_genres():
    data = tmdb_get("/genre/movie/list")
    if "genres" not in data:
        return {}

    return {genre["id"]: genre["name"] for genre in data["genres"]}


GENRES_MAP = get_genres()


def movie_from_tmdb_result(movie):
    movie_id = movie.get("id")

    credits = tmdb_get(f"/movie/{movie_id}/credits")
    cast_names = []

    for actor in credits.get("cast", [])[:8]:
        name = actor.get("name")
        if name:
            cast_names.append(name)

    genres = []

    if movie.get("genre_ids"):
        for genre_id in movie.get("genre_ids", []):
            genre_name = GENRES_MAP.get(genre_id)
            if genre_name:
                genres.append(genre_name)
    elif movie.get("genres"):
        for genre in movie.get("genres", []):
            if genre.get("name"):
                genres.append(genre["name"])

    return {
        "tmdb_id": movie_id,
        "title": movie.get("title") or movie.get("name"),
        "year": (movie.get("release_date") or movie.get("first_air_date") or "")[:4],
        "tmdb_rating": movie.get("vote_average"),
        "genres": ", ".join(genres),
        "cast": ", ".join(cast_names),
        "overview": movie.get("overview") or "Описание не найдено.",
        "poster_path": movie.get("poster_path"),
    }


def search_movie(title: str):
    data = tmdb_get("/search/movie", {"query": title})

    if "results" not in data or not data["results"]:
        return None

    return movie_from_tmdb_result(data["results"][0])


def get_movie_by_tmdb_id(tmdb_id):
    data = tmdb_get(f"/movie/{tmdb_id}")

    if "id" not in data:
        return None

    return movie_from_tmdb_result(data)


def get_poster_url(poster_path):
    if not poster_path:
        return None

    return f"https://image.tmdb.org/t/p/w500{poster_path}"


# -----------------------
# DB HELPERS
# -----------------------

def get_movie_by_id(movie_id):
    cursor.execute("""
        SELECT id, title, year, tmdb_rating, user_rating, genres, "cast", overview, status, poster_path
        FROM movies
        WHERE id = ?
    """, (movie_id,))
    return cursor.fetchone()


def insert_movie(movie):
    cursor.execute("SELECT id FROM movies WHERE tmdb_id = ?", (movie["tmdb_id"],))
    existing = cursor.fetchone()

    if existing:
        return existing[0], False

    cursor.execute("""
        INSERT INTO movies (
            tmdb_id, title, year, tmdb_rating, genres, "cast", overview, poster_path, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'new')
    """, (
        movie["tmdb_id"],
        movie["title"],
        movie["year"],
        movie["tmdb_rating"],
        movie["genres"],
        movie["cast"],
        movie["overview"],
        movie["poster_path"],
    ))

    conn.commit()
    return cursor.lastrowid, True


def get_movies_for_ai():
    cursor.execute("""
        SELECT id, title, year, tmdb_rating, user_rating, genres, "cast", overview, status
        FROM movies
        ORDER BY status ASC, id DESC
    """)
    rows = cursor.fetchall()

    movies = []
    for row in rows:
        movies.append({
            "id": row[0],
            "title": row[1],
            "year": row[2],
            "tmdb_rating": row[3],
            "user_rating": row[4],
            "genres": row[5],
            "cast": row[6],
            "overview": row[7],
            "status": row[8],
        })

    return movies


# -----------------------
# FORMATTERS
# -----------------------

def movie_card_text(movie):
    movie_id, title, year, tmdb_rating, user_rating, genres, cast, overview, status, poster_path = movie

    user_rating_text = user_rating if user_rating else "ещё не оценён"
    status_text = "просмотрен" if status == "watched" else "не просмотрен"

    return (
        f"🎬 <b>{title}</b> ({year})\n\n"
        f"⭐️ TMDB: {tmdb_rating}\n"
        f"🎭 Жанры: {genres or 'не указаны'}\n"
        f"🎥 В ролях: {cast or 'не указано'}\n"
        f"📌 Статус: {status_text}\n"
        f"🧠 Ваша оценка: {user_rating_text}\n\n"
        f"{overview}"
    )


async def send_movie_to_message(message, movie):
    movie_id = movie[0]
    status = movie[8]
    poster_url = get_poster_url(movie[9])
    text = movie_card_text(movie)

    if poster_url:
        await message.reply_photo(
            photo=poster_url,
            caption=text,
            parse_mode="HTML",
            reply_markup=movie_keyboard(movie_id, status),
        )
    else:
        await message.reply_text(
            text,
            parse_mode="HTML",
            reply_markup=movie_keyboard(movie_id, status),
        )


# -----------------------
# COMMANDS
# -----------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()

    await update.message.reply_text(
        "Я Kinodrop. Выбирай действие кнопками снизу.\n\n"
        "Можно просто написать обычным текстом: «посоветуй веселый фильм с ДиКаприо».",
        reply_markup=main_menu(),
    )


async def add_movie_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = " ".join(context.args)

    if not title:
        context.user_data["mode"] = "add"
        await update.message.reply_text("Напиши название фильма следующим сообщением.", reply_markup=main_menu())
        return

    await add_movie_by_title(update.message, title)


async def list_new(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_movies_list(update.message, status="new")


async def list_watched(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_movies_list(update.message, status="watched")


async def random_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_random_movie(update.message)


# -----------------------
# UI ACTIONS
# -----------------------

async def show_movies_list(message, status):
    if status == "new":
        cursor.execute("""
            SELECT id, title, year, printf('⭐ %.1f', tmdb_rating)
            FROM movies
            WHERE status = 'new'
            ORDER BY id DESC
        """)
        title = "📃 Непросмотренные фильмы"
        empty = "Непросмотренных фильмов нет. Пугающая эффективность."
    else:
        cursor.execute("""
            SELECT id, title, year, COALESCE(user_rating, 'без оценки')
            FROM movies
            WHERE status = 'watched'
            ORDER BY id DESC
        """)
        title = "✅ Просмотренные фильмы"
        empty = "Просмотренных фильмов пока нет. История кино семьи ещё девственно пуста."

    rows = cursor.fetchall()

    if not rows:
        await message.reply_text(empty, reply_markup=main_menu())
        return

    await message.reply_text(
        f"{title}\n\nНажми на фильм, чтобы открыть карточку и управлять им.",
        reply_markup=movies_list_keyboard(rows),
    )


async def send_random_movie(message):
    cursor.execute("""
        SELECT id, title, year, tmdb_rating, user_rating, genres, "cast", overview, status, poster_path
        FROM movies
        WHERE status = 'new'
    """)
    rows = cursor.fetchall()

    if not rows:
        await message.reply_text("Выбирать не из чего. Список пуст, как аргументы в споре «ну выбери ты».", reply_markup=main_menu())
        return

    movie = random.choice(rows)
    await send_movie_to_message(message, movie)


async def add_movie_by_title(message, title: str):
    movie = search_movie(title)

    if not movie:
        await message.reply_text("Не нашёл фильм. Проверь название или попробуй на английском.", reply_markup=main_menu())
        return

    movie_id, created = insert_movie(movie)
    saved_movie = get_movie_by_id(movie_id)

    if not created:
        await message.reply_text("Этот фильм уже есть в базе. Открываю карточку:", reply_markup=main_menu())
    else:
        await message.reply_text("Добавил фильм:", reply_markup=main_menu())

    await send_movie_to_message(message, saved_movie)


# -----------------------
# SMART ADVICE
# -----------------------

def clean_json_text(text):
    text = text.strip()

    if text.startswith("```json"):
        text = text.replace("```json", "", 1).strip()

    if text.startswith("```"):
        text = text.replace("```", "", 1).strip()

    if text.endswith("```"):
        text = text[:-3].strip()

    return text


def ask_ai_for_recommendation(user_query):
    movies = get_movies_for_ai()

    prompt = f"""
Ты кино-ассистент для пары, которая выбирает фильм на вечер.

Задача:
1. Сначала ищи подходящие фильмы среди локальной базы.
2. Используй только фильмы со status='new', если пользователь явно не просит просмотренные.
3. Учитывай жанры, актёров, описание, рейтинг TMDB и оценки пользователя.
4. Если в базе нет подходящих вариантов, предложи 1-3 внешних фильма, которых нет в базе.
5. Ответ верни строго JSON без markdown.

Запрос пользователя:
{user_query}

Локальная база:
{json.dumps(movies, ensure_ascii=False)}

Формат JSON:
{{
  "source": "local" или "external",
  "movie_ids": [1, 2, 3],
  "external_titles": ["Название фильма"],
  "comment": "короткое объяснение по-русски"
}}
"""

    response = openai_client.responses.create(
        model=OPENAI_MODEL,
        input=prompt,
    )

    text = clean_json_text(response.output_text)
    return json.loads(text)


async def smart_advice(message, query_text: str):
    await message.reply_text("Думаю. Да, боту тоже приходится спасать человеческий досуг.")

    try:
        result = ask_ai_for_recommendation(query_text)
    except Exception as e:
        print("OPENAI ERROR:")
        traceback.print_exc()

        await message.reply_text(
            "Умный совет сейчас сломался. Причина будет в терминале или Railway Logs.\n\n"
            f"Коротко: {type(e).__name__}: {e}",
            reply_markup=main_menu(),
        )
        return

    comment = result.get("comment", "Вот что получилось.")
    await message.reply_text(comment, reply_markup=main_menu())

    movie_ids = result.get("movie_ids", [])
    external_titles = result.get("external_titles", [])

    shown = 0

    for movie_id in movie_ids[:3]:
        movie = get_movie_by_id(movie_id)
        if movie and movie[8] == "new":
            await send_movie_to_message(message, movie)
            shown += 1

    if shown > 0:
        return

    for title in external_titles[:3]:
        movie = search_movie(title)

        if not movie:
            continue

        text = (
            f"🌍 <b>Вариант не из вашей базы</b>\n\n"
            f"🎬 <b>{movie['title']}</b> ({movie['year']})\n"
            f"⭐️ TMDB: {movie['tmdb_rating']}\n"
            f"🎭 Жанры: {movie['genres'] or 'не указаны'}\n"
            f"🎥 В ролях: {movie['cast'] or 'не указано'}\n\n"
            f"{movie['overview']}"
        )

        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Добавить в базу", callback_data=f"add_external:{movie['tmdb_id']}")]
        ])

        poster_url = get_poster_url(movie["poster_path"])

        if poster_url:
            await message.reply_photo(
                photo=poster_url,
                caption=text,
                parse_mode="HTML",
                reply_markup=keyboard,
            )
        else:
            await message.reply_text(
                text,
                parse_mode="HTML",
                reply_markup=keyboard,
            )

        shown += 1

    if shown == 0:
        await message.reply_text(
            "Не нашёл нормальный вариант. Даже искусственный интеллект иногда смотрит на кинематограф и молчит.",
            reply_markup=main_menu(),
        )


# -----------------------
# TEXT HANDLER
# -----------------------

async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    mode = context.user_data.get("mode")

    if text == "➕ Добавить фильм":
        context.user_data["mode"] = "add"
        await update.message.reply_text("Напиши название фильма следующим сообщением.", reply_markup=main_menu())
        return

    if text == "🎲 Случайный фильм":
        await send_random_movie(update.message)
        return

    if text == "📃 Непросмотренные":
        await show_movies_list(update.message, status="new")
        return

    if text == "✅ Просмотренные":
        await show_movies_list(update.message, status="watched")
        return

    if text == "🧠 Умный совет":
        context.user_data["mode"] = "smart"
        await update.message.reply_text(
            "Напиши обычным текстом, что хочешь посмотреть.\n\n"
            "Например: «посоветуй весёлый фильм с ДиКаприо».",
            reply_markup=main_menu(),
        )
        return

    if text == "⚙️ Управление":
        await update.message.reply_text(
            "Открой список непросмотренных или просмотренных фильмов.\n\n"
            "Теперь каждый фильм там кнопкой. Нажимаешь на фильм → открывается карточка → там уже удалить, вернуть или отметить просмотренным. Наконец-то не археология.",
            reply_markup=main_menu(),
        )
        return

    if mode == "add":
        context.user_data["mode"] = None
        await add_movie_by_title(update.message, text)
        return

    if mode == "smart":
        context.user_data["mode"] = None
        await smart_advice(update.message, text)
        return

    await smart_advice(update.message, text)


# -----------------------
# CALLBACKS
# -----------------------

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data

    await query.answer()

    if data.startswith("show:"):
        movie_id = data.split(":")[1]
        movie = get_movie_by_id(movie_id)

        if not movie:
            await query.message.reply_text("Фильм не найден. Видимо, уже удалён.")
            return

        await send_movie_to_message(query.message, movie)
        return

    if data.startswith("watched:"):
        _, rating_code, movie_id = data.split(":")

        rating_map = {
            "ok": "понравился",
            "masterpiece": "шедевр",
            "bad": "не понравился",
        }

        user_rating = rating_map.get(rating_code, "понравился")

        cursor.execute("""
            UPDATE movies
            SET status = 'watched', user_rating = ?
            WHERE id = ?
        """, (user_rating, movie_id))
        conn.commit()

        await query.message.reply_text(f"Отметил просмотренным: {user_rating}", reply_markup=main_menu())
        return

    if data.startswith("return:"):
        movie_id = data.split(":")[1]

        cursor.execute("""
            UPDATE movies
            SET status = 'new', user_rating = NULL
            WHERE id = ?
        """, (movie_id,))
        conn.commit()

        await query.message.reply_text("Вернул фильм в непросмотренные.", reply_markup=main_menu())
        return

    if data.startswith("delete_ask:"):
        movie_id = data.split(":")[1]
        movie = get_movie_by_id(movie_id)
        title = movie[1] if movie else "этот фильм"

        await query.message.reply_text(
            f"Удалить «{title}» из базы?",
            reply_markup=delete_confirm_keyboard(movie_id),
        )
        return

    if data.startswith("delete_yes:"):
        movie_id = data.split(":")[1]

        cursor.execute("DELETE FROM movies WHERE id = ?", (movie_id,))
        conn.commit()

        await query.message.reply_text("Удалил. Следов почти не осталось.", reply_markup=main_menu())
        return

    if data == "delete_no":
        await query.message.reply_text("Ок, не удаляю.", reply_markup=main_menu())
        return

    if data.startswith("add_external:"):
        tmdb_id = data.split(":")[1]
        movie = get_movie_by_tmdb_id(tmdb_id)

        if not movie:
            await query.message.reply_text("Не смог добавить фильм из TMDB. Великолепно, даже база кино устала.")
            return

        movie_id, created = insert_movie(movie)
        saved_movie = get_movie_by_id(movie_id)

        if created:
            await query.message.reply_text("Добавил в базу:", reply_markup=main_menu())
        else:
            await query.message.reply_text("Уже есть в базе. Открываю карточку:", reply_markup=main_menu())

        await send_movie_to_message(query.message, saved_movie)
        return


# -----------------------
# ERRORS
# -----------------------

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    print("BOT ERROR:")
    print(f"Update: {update}")
    traceback.print_exception(type(context.error), context.error, context.error.__traceback__)


# -----------------------
# MAIN
# -----------------------

def main():
    if not BOT_TOKEN:
        raise ValueError("Не найден BOT_TOKEN")
    if not TMDB_API_KEY:
        raise ValueError("Не найден TMDB_API_KEY")
    if not OPENAI_API_KEY:
        raise ValueError("Не найден OPENAI_API_KEY")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("add", add_movie_command))
    app.add_handler(CommandHandler("list", list_new))
    app.add_handler(CommandHandler("watched", list_watched))
    app.add_handler(CommandHandler("random", random_movie))

    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    app.add_error_handler(error_handler)

    print("Kinodrop запущен. Теперь с нормальными списками и управлением, как будто мы цивилизованные.")
    app.run_polling()


if __name__ == "__main__":
    main()