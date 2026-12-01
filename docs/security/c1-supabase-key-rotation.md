# C1: Supabase кілттерін ауыстыру (сайт тоқтамайтын рет)

**Неге:** `service_role` кілті (legacy JWT) ашық GitHub репосының алғашқы коммитінде (`.env.example`, 2026-04-22) жатыр.
Ол RLS-ті толық айналып өтеді. Жалғыз шешім — кілтті ауыстырып, ескісін сенімсіз ету.

**Код дайын:** backend-тегі `supabase-py` (prod 2.34.1) мен frontend-тегі `supabase-js` 2.103.0 жаңа `sb_publishable_…` /
`sb_secret_…` кілттерін қабылдайды. Env атаулары өзгермейді: `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`,
`VITE_SUPABASE_PUBLISHABLE_KEY`. Frontend-те кодқа салынған кілт жоқ: `client.ts` кілтті тек env-тен оқиды, ал `vite build`
кілт жоқ болса немесе legacy JWT (`eyJ…`) болса тоқтайды. Сондықтан қате env-пен жиналған сайт жарияланбайды.
Android APK құрастыруы алынып тасталды (2026-12-01), сондықтан қайта жинайтын мобильді қосымша жоқ.

## Реті

1. ✅ **Supabase Dashboard → Project Settings → API Keys:** publishable және secret кілттер жасалды.
2. ✅ **Локал env:** `backend/.env` (`SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`) және `.env.local`
   (`VITE_SUPABASE_PUBLISHABLE_KEY`) жаңа кілттерге ауысты.
3. ✅ **Dokploy:** bilim-backend env жаңа кілттерге ауысып, redeploy жасалды.
4. **Cloudflare Pages** → bilim-platform → Settings → Environment variables (Production және Preview):
   `VITE_SUPABASE_PUBLISHABLE_KEY` = publishable кілт → **Retry deployment**. Render-дегі frontend
   (`bilim-frontend.onrender.com`) әлі керек болса, онда да солай жасаңыз; керек болмаса — оны өшіріңіз.
   Тексеру: сайтқа кіріп, логин, тьютор және профиль беттерін ашыңыз.
5. **1–2 күн күтіңіз:** Dashboard → API Keys → Legacy бөлімінде `anon` пен `service_role` кілттерінің
   «last used» уақыты жаңармайтынына көз жеткізіңіз. Бұл ескі кілтпен ұмытылып қалған env жоқ екенін білдіреді.
6. **Legacy API кілттерін өшіру:** Dashboard → API Keys → Legacy → **Disable JWT-based API keys**.
7. **Legacy JWT secret-ті жою** (ағып кеткен `service_role` JWT-ны толық жарамсыз ету үшін):
   Dashboard → Project Settings → JWT Keys → legacy secret-ті жаңа signing key жүйесіне көшіріп (**Migrate**), жаңа кілтке
   **Rotate** жасаңыз. Access token мерзімі (әдепкіде 1 сағат) өткен соң legacy secret-ті **Revoke** етіңіз.
   Пайдаланушылардың сессиясы refresh token арқылы жаңарады; кейбіреуі қайта кіруі мүмкін.
8. **Тазалау:** Supabase Dashboard → Authentication → URL Configuration ішінде `kz.sana.bilim://…` redirect URL-дары
   қалса, оларды алып тастаңыз (мобильді қосымша енді жоқ).
9. **OpenAI:** сол коммиттегі ескі OpenAI кілті dashboard-та revoked екенін тексеріңіз; project budget / monthly limit қойыңыз.
10. **Қосымша (міндетті емес):** git тарихын тазалау (`git filter-repo`) + force push. Кілт қазірдің өзінде ашық болғандықтан,
    нақты қорғаныс — тек 1–7 қадамдар.

## Қайтару

1–5 қадамдардың кез келгенінде мәселе шықса, env-ке ескі мәндерді қайтарып, redeploy жасаңыз:
legacy кілттер 6-қадамға дейін жұмыс істей береді.
