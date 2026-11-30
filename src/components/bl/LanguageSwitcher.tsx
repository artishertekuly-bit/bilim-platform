// D103: тіл ауыстырғыш (kk / ru / en). Таңдау localStorage-та сақталады, әр API сұранысына X-Lang болып кетеді.
// Ауысқанда сервер мәтіндері (ұсыныстар, қателер, алдын ала қарау) жаңа тілде қайта сұралады.
import { useQueryClient } from '@tanstack/react-query';

import { Segmented } from '@/components/bl/ui';
import { useT } from '@/i18n';
import { LOCALES, type Locale } from '@/lib/locale';

// Тіл атауы әр тілде өз атымен (кім қай тілді іздесе, сол оқиды); `compact` — кіру беттерінің жоғарғы жағы үшін.
const SHORT: Record<Locale, string> = { kk: 'Қаз', ru: 'Рус', en: 'Eng' };

export default function LanguageSwitcher({ className, compact }: { className?: string; compact?: boolean }) {
  const { t, locale, setLocale } = useT();
  const queryClient = useQueryClient();
  return (
    <div className={className}>
      <Segmented<Locale>
        label={t('language.title')}
        size="sm"
        value={locale}
        onChange={(next) => {
          if (next === locale) return;
          setLocale(next);
          void queryClient.invalidateQueries();
        }}
        options={LOCALES.map((id) => ({ id, label: compact ? SHORT[id] : t(`language.${id}`) }))}
      />
    </div>
  );
}
