# C1: Supabase кілттерін ауыстыру (сайт тоқтамайтын рет)

**Неге:** `service_role` кілті (legacy JWT) ашық GitHub репосының алғашқы коммитінде (`.env.example`, 2026-04-22) жатыр
және әлі қолданыста. Ол RLS-ті толық айналып өтеді. Жалғыз шешім — кілтті ауыстырып, ескісін сенімсіз ету.

**Тексерілді (2026-12-01):** backend-тегі `supabase-py` (prod 2.34.1, local 2.28.2) кілт форматын тексермейді, ал frontend-тегі
`supabase-js` 2.103.0 жаңа `sb_publishable_…` / `sb_secret_…` кілттерін қолдайды. Код өзгертудің керегі жоқ,
тек env мәндері ауысады. Env атаулары сол күйі қалады: `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`,
`VITE_SUPABASE_PUBLISHABLE_KEY`.

**Маңызды:** Android APK `VITE_SUPABASE_PUBLISHABLE_KEY` айнымалысынсыз жиналады, сондықтан
`src/integrations/supabase/client.ts` ішіндегі fallback-ты (`DEFAULT_SUPABASE_ANON_KEY`) қолданады.
Legacy кілттерді өшірмес бұрын осы fallback ауысып, APK қайта жиналуы керек.

## Реті

1. **Supabase Dashboard → Project Settings → API Keys → "Publishable and secret API keys":**
   publishable кілт пен жаңа secret кілт (мысалы, атауы `backend`) жасаңыз. Legacy кілттерге **әзір тимеңіз**.
2. **Локалда тексеру:** `backend/.env` ішінде `SUPABASE_ANON_KEY` мәнін publishable кілтке, `SUPABASE_SERVICE_ROLE_KEY`
   мәнін secret кілтке ауыстырыңыз; `.env.local` ішінде `VITE_SUPABASE_PUBLISHABLE_KEY` мәнін publishable кілтке.
   Backend + frontend-ті локалда іске қосып, логинді, тьютор/емтихан бетін және профильді тексеріңіз.
3. **Dokploy** (`contabo_dokploy.bat` → `http://127.0.0.1:3000`) → bilim-backend → Environment:
   `SUPABASE_ANON_KEY` мен `SUPABASE_SERVICE_ROLE_KEY` мәндерін ауыстырып → **Redeploy**.
   Тексеру: `https://bilim-backend.duckdns.org/health` → `{"ok": true}`, сайтта логин мен тьютор жұмыс істеуі керек.
4. **Cloudflare Pages** → bilim-platform → Settings → Environment variables (Production):
   `VITE_SUPABASE_PUBLISHABLE_KEY` = publishable кілт → **Retry deployment**. Render-дегі frontend (`bilim-frontend.onrender.com`)
   әлі керек болса, онда да дәл солай өзгертіңіз; керек болмаса — оны өшіріңіз.
5. **APK:** publishable кілтті (ол құпия емес) маған жіберіңіз — `client.ts` fallback-ын ауыстырып коммиттеймін.
   Содан кейін APK-ны қайта жинап, қолданушыларға жаңартуды таратыңыз.
6. **1–2 күн күтіңіз:** Dashboard → API Keys → Legacy бөлімінде `anon` пен `service_role` кілттерінің
   «last used» уақыты жаңармайтынына көз жеткізіңіз (ескі APK немесе ұмытылған env қалмағанын білдіреді).
7. **Legacy API кілттерін өшіру:** Dashboard → API Keys → Legacy → **Disable JWT-based API keys**.
8. **Legacy JWT secret-ті жою** (ағып кеткен `service_role` JWT-ны толық жарамсыз ету үшін):
   Dashboard → Project Settings → JWT Keys → legacy secret-ті жаңа signing key жүйесіне көшіріп (**Migrate**),
   жаңа кілтке **Rotate** жасап, access token мерзімі (әдепкіде 1 сағат) өткен соң legacy secret-ті **Revoke** етіңіз.
   Пайдаланушылардың сессиясы refresh token арқылы жаңарады; кейбіреуі қайта кіруі мүмкін.
9. **OpenAI:** сол коммиттегі ескі OpenAI кілті dashboard-та revoked екенін тексеріңіз; project budget / monthly limit қойыңыз.
10. **Қосымша (міндетті емес):** git тарихын тазалау (`git filter-repo`) + force push. Кілт қазірдің өзінде ашық болғандықтан,
    нақты қорғаныс — тек 1–8 қадамдар.

## Қайтару

1–5 қадамдардың кез келгенінде мәселе шықса, env-ке ескі мәндерді қайтарып, redeploy жасаңыз:
legacy кілттер 7-қадамға дейін жұмыс істей береді.
