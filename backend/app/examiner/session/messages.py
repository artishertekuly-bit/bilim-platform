"""D103: емтихан хабарламаларының ru/en аудармасы (app.i18n_messages каталогына тіркеледі).

Сервис хабарламаны бұрынғыдай қазақша жазады; exception handler (X-Lang), сессияның ескертуі (composition.lang)
мен модерацияның мәтіні осы каталогтан аударылады. Каталогта жоқ хабарлама қазақша қалады.
"""

from __future__ import annotations

from ...i18n_messages import register

MODERATION_WARNING = "Ескерту (1/2): жауап академиялық ережеге сай емес. Осы тапсырмаға қайта жауап беріп көріңіз."
MODERATION_BLOCK = "Сессия ереже бұзушылыққа байланысты уақытша тоқтатылды (2/2). Мұғаліміңіз қарайды."

FEYNMAN_TOO_SHORT = ("Түсіндірме тым қысқа: тапсырмада көрсетілген ең аз сөз санына жетпейді. "
                     "Толықтырып, қайта жіберіңіз.")
EXPLANATION_AFTER_EXAM = "Түсіндірме емтихан аяқталғаннан кейін нәтиже бетінде ашылады."

register({
    # D107
    FEYNMAN_TOO_SHORT: {
        "ru": "Объяснение слишком короткое: в нём меньше слов, чем указано в задании. Дополните его и отправьте снова.",
        "en": "The explanation is too short: it has fewer words than the task asks for. Expand it and send it again."},
    EXPLANATION_AFTER_EXAM: {
        "ru": "Пояснение откроется на странице результата после завершения экзамена.",
        "en": "The explanation opens on the result page after the exam ends."},
    # дайындау (D93) — сессияның ескертуі ретінде сақталады
    "Бұл тақырып бойынша жеткілікті тапсырма құрылмады. Басқа тақырыпты таңдап көріңіз.": {
        "ru": "По этой теме не удалось составить достаточно заданий. Попробуйте выбрать другую тему.",
        "en": "Not enough tasks could be prepared for this topic. Please try another topic."},
    "Тапсырмаларды дайындау кезінде қате шықты. Сәлден кейін деңгейді қайта бастап көріңіз.": {
        "ru": "При подготовке заданий произошла ошибка. Попробуйте начать уровень заново чуть позже.",
        "en": "Something went wrong while preparing the tasks. Please restart the level shortly."},
    "Тапсырмаларды дайындау үзіліп қалды. Деңгейді қайта бастаңыз.": {
        "ru": "Подготовка заданий прервалась. Начните уровень заново.",
        "en": "Preparing the tasks was interrupted. Please restart the level."},
    "Бүгін жаңа тапсырма құру шегі бітті. Тапсырмасы дайын тақырыптарды тапсыра аласыз, жаңа тақырыпты ертең бастаңыз.": {
        "ru": "Лимит создания новых заданий на сегодня исчерпан. Можно сдавать темы с готовыми заданиями, "
              "новую тему начните завтра.",
        "en": "Today's limit for creating new tasks is used up. You can take topics that already have tasks; "
              "start a new topic tomorrow."},
    # бастау
    "Бұл тақырып бойынша дерекқорда материал жоқ. Тақырыпты басқаша жазып көріңіз.": {
        "ru": "В базе данных нет материала по этой теме. Попробуйте сформулировать тему иначе.",
        "en": "The database has no material on this topic. Please try wording the topic differently."},
    "Бұл пәннің оқулығы дерекқорда әлі жоқ. «Пән бойынша тест» тапсыра аласыз.": {
        "ru": "Учебника по этому предмету в базе данных пока нет. Можно пройти «Тест по предмету».",
        "en": "This subject's textbook is not in the database yet. You can take the “Subject test”."},
    "Бұл тақырып бойынша банкте сұрақ табылмады. Тақырыпты басқаша жазып көріңіз немесе бос қалдырыңыз.": {
        "ru": "В банке нет вопросов по этой теме. Сформулируйте тему иначе или оставьте поле пустым.",
        "en": "The bank has no questions on this topic. Try wording it differently or leave it empty."},
    "Бұл масштаб бойынша сұрақ банкі әлі толмаған. Кейінірек қайталап көріңіз немесе басқа тақырып таңдаңыз.": {
        "ru": "Банк вопросов по этому разделу ещё не заполнен. Повторите позже или выберите другую тему.",
        "en": "The question bank for this scope is not ready yet. Try again later or choose another topic."},
    "Сізде аяқталмаған емтихан бар.": {"ru": "У вас есть незавершённый экзамен.",
                                      "en": "You have an unfinished exam."},
    "Мұндай деңгей жоқ.": {"ru": "Такого уровня нет.", "en": "There is no such level."},
    "Тақырыпты жазыңыз.": {"ru": "Напишите тему.", "en": "Please write a topic."},
    "Пән табылмады.": {"ru": "Предмет не найден.", "en": "Subject not found."},
    "Тақырып табылмады.": {"ru": "Тема не найдена.", "en": "Topic not found."},
    "Оқулық табылмады.": {"ru": "Учебник не найден.", "en": "Textbook not found."},
    "Бұл сұраныстың id-і басқа мазмұнмен қолданылған.": {
        "ru": "Этот id запроса уже использован с другим содержимым.",
        "en": "This request id was already used with different content."},
    # сессия мен жауап
    "Сессия табылмады.": {"ru": "Сессия не найдена.", "en": "Session not found."},
    "Сессия уақытша тоқтатылды. Мұғаліміңізге хабарласыңыз.": {
        "ru": "Сессия временно приостановлена. Обратитесь к учителю.",
        "en": "The session is paused. Please contact your teacher."},
    "Сессия аяқталған.": {"ru": "Сессия завершена.", "en": "The session has ended."},
    "Сессия әлі басталған жоқ.": {"ru": "Сессия ещё не началась.", "en": "The session has not started yet."},
    "Сессия әлі аяқталған жоқ.": {"ru": "Сессия ещё не завершена.", "en": "The session is not finished yet."},
    "Тапсырма табылмады.": {"ru": "Задание не найдено.", "en": "Task not found."},
    "Бұл тапсырмаға жауап берілген.": {"ru": "На это задание уже дан ответ.", "en": "This task is already answered."},
    "Тапсырмалар ретімен беріледі: алдымен ағымдағы тапсырмаға жауап беріңіз.": {
        "ru": "Задания идут по порядку: сначала ответьте на текущее задание.",
        "en": "Tasks go in order: please answer the current task first."},
    "Түсіндірме табылмады.": {"ru": "Пояснение не найдено.", "en": "Explanation not found."},
    "Диалог қадамдарының шегіне жеттіңіз.": {"ru": "Достигнут предел шагов диалога.",
                                             "en": "You have reached the dialog step limit."},
    "Жауап табылмады.": {"ru": "Ответ не найден.", "en": "Answer not found."},
    "Код арқылы тексерілген тапсырмаға ЖИ шағымы берілмейді.": {
        "ru": "Задание, проверенное автоматически, нельзя обжаловать через ИИ.",
        "en": "An automatically checked task cannot be appealed to the AI."},
    MODERATION_WARNING: {
        "ru": "Предупреждение (1/2): ответ не соответствует академическим правилам. Попробуйте ответить на это "
              "задание ещё раз.",
        "en": "Warning (1/2): the answer breaks the academic rules. Please try answering this task again."},
    MODERATION_BLOCK: {
        "ru": "Сессия временно остановлена из-за нарушения правил (2/2). Её рассмотрит учитель.",
        "en": "The session is paused because of a rule violation (2/2). Your teacher will review it."},
})
