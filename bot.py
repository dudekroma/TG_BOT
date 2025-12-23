import os
import pandas as pd
import logging
import datetime
import warnings
import re
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes
from dotenv import load_dotenv

# Настройки
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)
warnings.filterwarnings('ignore')

load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# Хранилище данных
SCHEDULES = {}
DAYS_MAP = {0: "понедельник", 1: "вторник", 2: "среда", 3: "четверг", 4: "пятница", 5: "суббота", 6: "воскресенье"}


def load_all_data():
    """Загрузка всех курсов"""
    global SCHEDULES
    data_dir = "data"
    if not os.path.exists(data_dir):
        os.makedirs(data_dir)
        return

    for filename in os.listdir(data_dir):
        if filename.endswith(".xlsx"):
            path = os.path.join(data_dir, filename)
            course_name = None
            for i in range(1, 6):
                if f"{i} курс" in filename:
                    course_name = f"{i} курс"
                    break

            if not course_name:
                course_name = filename.replace(".xlsx", "")

            try:
                # Читаем без заголовка, чтобы захватить все строки
                df = pd.read_excel(path, header=None)
                # Заполняем дни недели вниз (объединенные ячейки)
                df[0] = df[0].ffill()
                SCHEDULES[course_name] = df
                logger.info(f"✅ Загружен: {course_name}")
            except Exception as e:
                logger.error(f"❌ Ошибка загрузки {filename}: {e}")


# --- УМНЫЙ ПОИСК КОЛОНКИ ---

def get_group_column(df, group_num):
    """
    Ищет колонку группы с помощью Regex.
    Находит: "1", "гр.1", "1 гр", "1,2" (лекции), но игнорирует "1 поток".
    """
    group_str = str(group_num).strip()

    # Регулярка: ищет цифру, окруженную границами слова или не-цифрами
    # (?<!\d) - слева нет цифры
    # (?!\d) - справа нет цифры
    pattern = re.compile(r'(?<!\d)' + re.escape(group_str) + r'(?!\d)', re.IGNORECASE)

    # Ищем в первых 25 строках (увеличили диапазон для сложных шапок)
    for r in range(25):
        for c in range(len(df.columns)):
            val = str(df.iat[r, c]).lower().strip()

            # Чистка от "плавающих" точек Excel (1.0 -> 1)
            if val.endswith('.0'):
                val = val[:-2]

            # 1. Пропускаем, если это номер ПОТОКА или СЕМЕСТРА (чтобы не путать группу 1 и 1 поток)
            if "поток" in val or "семестр" in val or "смена" in val:
                continue

            # 2. Поиск точного вхождения числа
            # Если ячейка содержит искомую группу (например "1" или "гр.1" или "1, 2")
            if pattern.search(val):
                return c

    return None


def extract_schedule(course, group_num, day_name):
    """Парсит расписание"""
    if course not in SCHEDULES: return "Данные курса не найдены."
    df = SCHEDULES[course]
    day_name = day_name.lower()

    if day_name == "воскресенье":
        return "🎉 Воскресенье — выходной!"

    col_idx = get_group_column(df, group_num)
    if col_idx is None:
        return f"⚠️ Группа {group_num} не найдена в файле расписания.\nПопробуйте выбрать другую группу в меню."

    res = []
    # Поиск строк с нужным днем недели
    day_rows = df[df[0].str.contains(day_name, case=False, na=False)]

    for idx, row in day_rows.iterrows():
        # Время обычно во 2-й колонке (индекс 1)
        time_val = str(row[1]) if pd.notna(row[1]) else ""
        # Предмет в найденной колонке
        lesson_val = str(row[col_idx]) if pd.notna(row[col_idx]) else ""

        # Если ячейка не пустая
        if lesson_val.strip() and lesson_val.lower() != "nan":
            # Аудитория часто справа (+1), но иногда через одну. Проверяем +1:
            room_val = ""
            if col_idx + 1 < len(df.columns):
                potential_room = str(df.iat[idx, col_idx + 1])
                # Если похоже на аудиторию (число или короткий текст), берем
                if potential_room.strip() and potential_room.lower() != "nan":
                    room_val = f" 📍 {potential_room}"

            # Форматирование времени (убираем лишние секунды если есть)
            time_val = time_val.replace(".0", "")

            res.append(f"🕒 *{time_val}*\n📚 {lesson_val}{room_val}")

    if not res:
        return f"📅 *{day_name.capitalize()}*\nЗанятий нет (или лекция объединена с другой группой, проверьте соседние)."

    return f"📅 *{day_name.capitalize()} (Группа {group_num})*\n\n" + "\n\n".join(res)


# --- ОБРАБОТЧИКИ ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    load_all_data()
    text = "👋 Привет! Выберите курс:"
    keyboard = []
    # Сортировка курсов, чтобы шли 1, 2, 3, 4
    sorted_courses = sorted(SCHEDULES.keys())

    for c in sorted_courses:
        keyboard.append([InlineKeyboardButton(c, callback_data=f"c_{c}")])

    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    # answer() нужен, чтобы убрались "часики" загрузки на кнопке
    await query.answer()

    # 1. Выбор курса
    if data.startswith("c_"):
        course = data.split("_")[1]
        context.user_data["course"] = course
        df = SCHEDULES[course]

        # Собираем все числа, которые похожи на группы, из шапки
        found_groups = set()
        for r in range(25):  # Ищем в топ-25 строках
            for c in range(len(df.columns)):
                val = str(df.iat[r, c]).lower()
                # Игнорируем потоки и семестры при сборе списка кнопок
                if "поток" in val or "семестр" in val:
                    continue

                # Ищем числа от 1 до 19 (обычно группы такие)
                # Регулярка ищет числа, стоящие отдельно или с 'гр'
                matches = re.findall(r'(?<!\d)([1-9]|1[0-9])(?!\d)', val)
                for m in matches:
                    found_groups.add(m)

        # Если не нашли, даем стандартный список 1-12
        if not found_groups:
            groups = [str(i) for i in range(1, 13)]
        else:
            # Сортируем числами, а не строками (1, 2, 10, а не 1, 10, 2)
            groups = sorted(list(found_groups), key=int)

        keyboard = []
        row = []
        for g in groups:
            row.append(InlineKeyboardButton(f"{g}", callback_data=f"g_{g}"))
            if len(row) == 4:
                keyboard.append(row)
                row = []
        if row: keyboard.append(row)

        keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data="back_to_courses")])
        await query.edit_message_text(f"Курс: {course}\nВыберите группу:", reply_markup=InlineKeyboardMarkup(keyboard))

    # 2. Выбор группы
    elif data.startswith("g_"):
        group = data.split("_")[1]
        context.user_data["group"] = group

        keyboard = [
            [InlineKeyboardButton("Сегодня", callback_data="day_today"),
             InlineKeyboardButton("Завтра", callback_data="day_tomorrow")],
            [InlineKeyboardButton("Пн", callback_data="day_понедельник"),
             InlineKeyboardButton("Вт", callback_data="day_вторник"),
             InlineKeyboardButton("Ср", callback_data="day_среда")],
            [InlineKeyboardButton("Чт", callback_data="day_четверг"),
             InlineKeyboardButton("Пт", callback_data="day_пятница"),
             InlineKeyboardButton("Сб", callback_data="day_суббота")],
            [InlineKeyboardButton("🔙 Назад к группам", callback_data=f"c_{context.user_data['course']}")]
        ]
        await query.edit_message_text(f"Группа {group}. Выберите день:", reply_markup=InlineKeyboardMarkup(keyboard))

    # 3. Показ расписания
    elif data.startswith("day_"):
        day_code = data.split("_")[1]
        course = context.user_data.get("course")
        group = context.user_data.get("group")

        now = datetime.datetime.now()
        if day_code == "today":
            day_name = DAYS_MAP[now.weekday()]
        elif day_code == "tomorrow":
            day_name = DAYS_MAP[(now.weekday() + 1) % 7]
        else:
            day_name = day_code

        text = extract_schedule(course, group, day_name)

        # Кнопка назад возвращает к выбору дня
        keyboard = [[InlineKeyboardButton("🔙 Назад", callback_data=f"g_{group}")]]
        await query.edit_message_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(keyboard))

    # 4. Возврат в начало
    elif data == "back_to_courses":
        # Генерируем клавиатуру заново и РЕДАКТИРУЕМ сообщение (чтобы не было ошибки)
        keyboard = []
        for c in sorted(SCHEDULES.keys()):
            keyboard.append([InlineKeyboardButton(c, callback_data=f"c_{c}")])
        await query.edit_message_text("👋 Выберите курс:", reply_markup=InlineKeyboardMarkup(keyboard))


async def teacher_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Пример: `/teacher Иванов`", parse_mode="Markdown")
        return
    search_q = context.args[0].lower()
    found = []

    for course, df in SCHEDULES.items():
        # Быстрый поиск по строкам
        df_str = df.astype(str).apply(lambda x: x.str.lower())
        mask = df_str.apply(lambda x: x.str.contains(search_q, na=False)).any(axis=1)
        res_rows = df[mask]

        for idx, row in res_rows.iterrows():
            day = str(row[0]).replace('nan', '')
            time = str(row[1]).replace('nan', '')
            # Ищем саму ячейку с совпадением
            text_match = ""
            for cell in row:
                if search_q in str(cell).lower():
                    text_match = str(cell)[:40]  # Обрезаем если очень длинно
                    break

            found.append(f"🔹 {course} | {day} {time}\n   {text_match}")
            if len(found) > 10: break

    if not found:
        await update.message.reply_text("Ничего не найдено.")
    else:
        await update.message.reply_text("🔎 Результаты:\n\n" + "\n\n".join(found[:10]))


def main():
    load_all_data()
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("teacher", teacher_search))
    app.add_handler(CallbackQueryHandler(handle_callback))

    print("Бот работает...")
    app.run_polling()

if __name__ == "__main__":
    main()