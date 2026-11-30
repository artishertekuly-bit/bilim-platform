// QR-дан ашылатын бет (D46): /games/join?code=XXXXXX — бөлмеге кіріп, бірден бөлме бетіне апарады.
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';

import { BareScreen, ButtonLink, LoadingBlock, StateCard, TopBar } from '@/components/bl/ui';
import { useAuth } from '@/lib/auth-context';
import { tr, useT } from '@/i18n';
import { GamesApiError, useGamesApi } from '@/lib/games-api';

export default function GameJoinPage() {
  const { t } = useT();
  const [params] = useSearchParams();
  const api = useGamesApi();
  const { session } = useAuth();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);
  const code = (params.get('code') ?? '').trim().toUpperCase();

  useEffect(() => {
    if (!session?.access_token || started.current) return;
    started.current = true;
    if (!/^[2-9A-HJKMNP-Z]{6}$/.test(code)) {
      setError(tr('games.join.badCode'));
      return;
    }
    api
      .join(code)
      .then((view) => navigate(`/games/rooms/${view.room.room_id}`, { replace: true }))
      .catch((err) => setError(err instanceof GamesApiError ? err.message : tr('games.joinFailed')));
  }, [api, code, navigate, session?.access_token]);

  return (
    <BareScreen header={<TopBar back="/games" backLabel={t('games.backToGames')} title={t('games.join.title')} />}>
      <div className="px-4 pt-2">
        {error ? (
          <StateCard mark="!" title={t('games.joinFailedTitle')} text={error}>
            <ButtonLink to="/games">{t('games.backToGames')}</ButtonLink>
          </StateCard>
        ) : (
          <LoadingBlock label={t('games.join.joining')} rows={2} />
        )}
      </div>
    </BareScreen>
  );
}
