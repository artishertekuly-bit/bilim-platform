-- D104: бөлменің «preparing» күйі. Аралас деңгейлі колодаға тапсырма генерацияланатын болса, бөлме бірден ашылады,
-- колода фонда құрылады (Fast Lane бір минуттан асуы мүмкін, ал прокси сұранысты ~100 секундта үзеді). Дайын болғанда
-- бөлме lobby-ге (сыныптық) не playing-ке (жеке, ботпен) өтеді; сәтсіз болса — abandoned (result.error).

alter table games.rooms
  drop constraint rooms_status_check,
  add constraint rooms_status_check check (status in ('preparing', 'lobby', 'playing', 'finished', 'abandoned'));
