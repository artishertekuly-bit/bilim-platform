// 404 (дизайн: SystemStates.dc.html · «404»).
import { useEffect } from 'react';

import { NotFoundScreen } from '@/components/bl/SystemScreens';
import { useT } from '@/i18n';

export default function NotFound() {
  const { t } = useT();
  const title = t('system.notFound.title');
  useEffect(() => {
    document.title = `404 · ${title} · Bilim`;
  }, [title]);
  return <NotFoundScreen />;
}
