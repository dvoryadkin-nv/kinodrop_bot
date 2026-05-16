import os
import random
import sqlite3
import requests
from dotenv import load_dotenv

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
TMDB_API_KEY = os.getenv("TMDB_API_KEY")

conn = sqlite3.connect("movies.db", check_same_thread=False)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER,
    title TEXT,
    year TEXT,
    tmdb_rating REAL,
    user_rating TEXT,
    genres TEXT,
    overview TEXT,
    poster_path TEXT,
    status TEXT DEFAULT 'new'
)
""")
conn.commit()


def ensure_columns():
    columns = [row[1] for row in cursor.execute("PRAGMA table_info(movies)").fetchall()]

    new_columns = {
        "tmdb_id": "INTEGER",
        "tmdb_rating": "REAL",
        "user_rating": "TEXT",
        "genres": "TEXT",
        "poster_path": "TEXT",
    }

    for column, column_type in new_columns.items():
        if column not in columns:
            cursor.execute(f"ALTER TABLE movies ADD COLUMN {column} {column_type}")

    conn.commit()


ensure_columns()


def get_genres():
    url = "https://api.themoviedb.org/3/genre/movie/list"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "ru-RU",
    }

    response = requests.get(url, params=params)
    data = response.json()

    if "genres" not in data:
        return {}

    return {genre["id"]: genre["name"] for genre in data["genres"]}


GENRES_MAP = get_genres()


def search_movie(title: str):
    url = "https://api.themoviedb.org/3/search/movie"
    params = {
        "api_key": TMDB_API_KEY,
        "query": title,
        "language": "ru-RU",
    }

    response = requests.get(url, params=params)
    data = response.json()

    if "results" not in data or not data["results"]:
        return None

    movie = data["results"][0]

    genres = []
    for genre_id in movie.get("genre_ids", []):
        genre_name = GENRES_MAP.get(genre_id)
        if genre_name:
            genres.append(genre_name)

    return {
        "tmdb_id": movie.get("id"),
        "title": movie.get("title"),
        "year": movie.get("release_date", "")[:4],
        "tmdb_rating": movie.get("vote_average"),
        "genres": ", ".join(genres),
        "overview": movie.get("overview") or "Описание не найдено. TMDB тоже иногда делает вид, что работает.",
        "poster_path": movie.get("poster_path"),
    }


def get_poster_url(poster_path):
    if not poster_path:
        return None

    return f"https://image.tmdb.org/t/p/w500{poster_path}"


def movie_card_text(movie):
    movie_id, title, year, tmdb_rating, user_rating, genres, overview = movie

    rating_text = user_rating if user_rating else "ещё не оценён"

    return (
        f"🎬 <b>{title}</b> ({year})\n\n"
        f"⭐️ TMDB: {tmdb_rating}\n"
        f"🎭 Жанры: {genres or 'не указаны'}\n"
        f"🧠 Ваша оценка: {rating_text}\n\n"
        f"{overview}"
    )


def movie_keyboard(movie_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Просмотрено", callback_data=f"watched:ok:{movie_id}"),
            InlineKeyboardButton("❤️ Шедевр", callback_data=f"watched:masterpiece:{movie_id}"),
        ],
        [
            InlineKeyboardButton("👎 Не понравился", callback_data=f"watched:bad:{movie_id}"),
            InlineKeyboardButton("🎲 Другой фильм", callback_data="random"),
        ],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "Я Kinodrop. Бот, который спасает брак от вопроса «что смотрим?»\n\n"
        "Команды:\n"
        "/add название фильма — добавить фильм\n"
        "/list — список непросмотренных\n"
        "/random — выбрать случайный фильм\n"
        "/help — помощь"
    )

    await update.message.reply_text(text)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "Как пользоваться:\n\n"
        "1. Добавить фильм:\n"
        "/add Interstellar\n\n"
        "2. Посмотреть список:\n"
        "/list\n\n"
        "3. Получить случайный фильм:\n"
        "/random\n\n"
        "4. После выбора нажми кнопку оценки под фильмом."
    )

    await update.message.reply_text(text)


async def add_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = " ".join(context.args)

    if not title:
        await update.message.reply_text("Напиши название фильма после /add. Например: /add Interstellar")
        return

    movie = search_movie(title)

    if not movie:
        await update.message.reply_text("Не нашёл такой фильм. Либо название странное, либо API опять решил пожить своей жизнью.")
        return

    cursor.execute("SELECT id FROM movies WHERE tmdb_id = ?", (movie["tmdb_id"],))
    existing_movie = cursor.fetchone()

    if existing_movie:
        await update.message.reply_text("Этот фильм уже есть в списке. Мы тут не склад дублей открываем.")
        return

    cursor.execute("""
        INSERT INTO movies (
            tmdb_id, title, year, tmdb_rating, genres, overview, poster_path, status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, 'new')
    """, (
        movie["tmdb_id"],
        movie["title"],
        movie["year"],
        movie["tmdb_rating"],
        movie["genres"],
        movie["overview"],
        movie["poster_path"],
    ))

    conn.commit()

    cursor.execute("""
        SELECT id, title, year, tmdb_rating, user_rating, genres, overview, poster_path
        FROM movies
        WHERE tmdb_id = ?
    """, (movie["tmdb_id"],))

    saved_movie = cursor.fetchone()
    movie_id = saved_movie[0]

    text = movie_card_text(saved_movie[:7])
    poster_url = get_poster_url(saved_movie[7])

    if poster_url:
        await update.message.reply_photo(
            photo=poster_url,
            caption=f"Добавил в список:\n\n{text}",
            parse_mode="HTML",
            reply_markup=movie_keyboard(movie_id),
        )
    else:
        await update.message.reply_text(
            f"Добавил в список:\n\n{text}",
            parse_mode="HTML",
            reply_markup=movie_keyboard(movie_id),
        )


async def list_movies(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cursor.execute("""
        SELECT id, title, year, tmdb_rating
        FROM movies
        WHERE status = 'new'
        ORDER BY id DESC
    """)
    rows = cursor.fetchall()

    if not rows:
        await update.message.reply_text("Список пуст. Нечего смотреть. Семейный вечер официально под угрозой.")
        return

    text = "📃 Непросмотренные фильмы:\n\n"

    for movie_id, title, year, tmdb_rating in rows:
        text += f"{movie_id}. {title} ({year}) — ⭐️ {tmdb_rating}\n"

    await update.message.reply_text(text)


async def random_movie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cursor.execute("""
        SELECT id, title, year, tmdb_rating, user_rating, genres, overview, poster_path
        FROM movies
        WHERE status = 'new'
    """)
    rows = cursor.fetchall()

    if not rows:
        message = "Нечего выбирать. Всё просмотрено или список пуст. Удивительно продуктивная пустота."
        if update.callback_query:
            await update.callback_query.message.reply_text(message)
        else:
            await update.message.reply_text(message)
        return

    movie = random.choice(rows)
    movie_id = movie[0]

    text = movie_card_text(movie[:7])
    poster_url = get_poster_url(movie[7])

    if update.callback_query:
        await update.callback_query.answer()

        if poster_url:
            await update.callback_query.message.reply_photo(
                photo=poster_url,
                caption=text,
                parse_mode="HTML",
                reply_markup=movie_keyboard(movie_id),
            )
        else:
            await update.callback_query.message.reply_text(
                text,
                parse_mode="HTML",
                reply_markup=movie_keyboard(movie_id),
            )
    else:
        if poster_url:
            await update.message.reply_photo(
                photo=poster_url,
                caption=text,
                parse_mode="HTML",
                reply_markup=movie_keyboard(movie_id),
            )
        else:
            await update.message.reply_text(
                text,
                parse_mode="HTML",
                reply_markup=movie_keyboard(movie_id),
            )


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data

    if data == "random":
        await random_movie(update, context)
        return

    if data.startswith("watched:"):
        parts = data.split(":")
        rating_code = parts[1]
        movie_id = parts[2]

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

        await query.answer("Отметил просмотренным")

        await query.message.reply_text(
            f"Записал оценку: {user_rating}. База ваших вкусов стала на один пункт умнее."
        )


def main():
    if not BOT_TOKEN:
        raise ValueError("Не найден BOT_TOKEN в .env")

    if not TMDB_API_KEY:
        raise ValueError("Не найден TMDB_API_KEY в .env")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("add", add_movie))
    app.add_handler(CommandHandler("list", list_movies))
    app.add_handler(CommandHandler("random", random_movie))
    app.add_handler(CallbackQueryHandler(button_handler))

    print("Бот запущен. Мир стал на 0.0001% удобнее.")
    app.run_polling()


if __name__ == "__main__":
    main()