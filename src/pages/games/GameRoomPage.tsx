// Ойын бөлмесі (дизайн: GameWaiting.dc.html, GameRoom.dc.html, GameResult.dc.html; geimifikatsiya §5–§7,
// D46, D52, D53, D67): лобби (код, ойыншылар) → ойын → нәтиже. Күй сервердікі: бет әрекет жібереді,
// жаңа проекцияны жауаптан және Realtime арналарынан алады.
import { useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';

import { Banner, BareScreen, Button, ButtonLink, ConfirmSheet, LoadingBlock, StateCard, TopBar } from '@/components/bl/ui';
import AuctionView from '@/components/games/AuctionView';
import BaigeView from '@/components/games/BaigeView';
import BattleshipView from '@/components/games/BattleshipView';
import BunkerView from '@/components/games/BunkerView';
import CheckersView from '@/components/games/CheckersView';
import ConquestView from '@/components/games/ConquestView';
import DebateView from '@/components/games/DebateView';
import EscapeRoomView from '@/components/games/EscapeRoomView';
import FactCheckView from '@/components/games/FactCheckView';
import { ActionError, type ResultRow } from '@/components/games/GameUi';
import { PlayerGrid, Podium, ResultsTable, RoomCode } from '@/components/games/RoomParts';
import SpyfallView from '@/components/games/SpyfallView';
import TowerDefenseView from '@/components/games/TowerDefenseView';
import type { GameViewProps } from '@/components/games/types';
import { useT } from '@/i18n';
import { GAME_TITLE, GamesApiError, MIN_PLAYERS_HINT, useGamesApi, useLiveRoom, type GameAction, type GameType } from '@/lib/games-api';
import { FINISH_REASON, FINISH_TITLE, prepareErrorText, scoreUnit } from '@/lib/games-ui';

const VIEWS: Record<GameType, (props: GameViewProps) => JSX.Element> = {
  conquest: ConquestView,
  checkers: CheckersView,
  battleship: BattleshipView,
  debate: DebateView,
  baige: BaigeView,
  auction: AuctionView,
  fact_check: FactCheckView,
  escape_room: EscapeRoomView,
  tower_defense: TowerDefenseView,
  spyfall: SpyfallView,
  bunker: BunkerView,
};

export default function GameRoomPage() {
  const { t } = useT();
  const { roomId } = useParams<{ roomId: string }>();
  const api = useGamesApi();
  const navigate = useNavigate();
  const live = useLiveRoom(roomId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const view = live.data;

  const run = async (operation: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await operation();
    } catch (err) {
      setError(err instanceof GamesApiError ? err.message : t('games.actionFailed'));
      void live.refetch();
    } finally {
      setBusy(false);
    }
  };

  const act = (action: GameAction) =>
    run(async () => {
      if (!roomId) return;
      live.setView(await api.act(roomId, action));
    });

  const start = () =>
    run(async () => {
      if (roomId) live.setView(await api.start(roomId));
    });
  const leave = () =>
    run(async () => {
      if (!roomId) return;
      await api.leave(roomId);
      navigate('/games', { replace: true });
    });

  const title = view ? GAME_TITLE[view.room.game_type] : t('games.game');

  if (live.isLoading) {
    return (
      <BareScreen header={<TopBar back="/games" backLabel={t('games.backToGames')} title={title} />}>
        <div className="px-4 pt-2">
          <LoadingBlock rows={3} />
        </div>
      </BareScreen>
    );
  }
  if (live.error || !view) {
    return (
      <BareScreen header={<TopBar back="/games" backLabel={t('games.backToGames')} title={title} />}>
        <div className="px-4 pt-2">
          <StateCard mark="404" title={t('games.roomNotFound')} text={live.error instanceof GamesApiError ? live.error.message : t('games.roomMaybeClosed')}>
            <ButtonLink to="/games">{t('games.backToGames')}</ButtonLink>
          </StateCard>
        </div>
      </BareScreen>
    );
  }

  const { room } = view;
  const seated = room.players.filter((p) => !p.left);
  const isHost = Boolean(room.is_host);
  const isPlayer = view.me.seat !== null && !view.me.left;
  const GameView = VIEWS[room.game_type];
  const results = (view.public?.results as ResultRow[] | undefined) ?? [];
  const reason = view.public?.finish_reason as string | undefined;
  const oneVsOne = room.max_players === 2;

  if (room.status === 'abandoned') {
    return (
      <BareScreen header={<TopBar back="/games" backLabel={t('games.backToGames')} title={title} />}>
        <div className="px-4 pt-2">
          <StateCard mark="—" title={t('games.roomClosed')} text={room.error ? prepareErrorText(room.error) : t('games.room.closedText')}>
            <ButtonLink to="/games">{t('games.backToGames')}</ButtonLink>
          </StateCard>
        </div>
      </BareScreen>
    );
  }

  if (room.status === 'lobby' || room.status === 'preparing') {
    // D104: тапсырмалар фонда құрылып жатыр — бөлме ашық, сыныптастар кіре береді, дайын болғанда өзі жаңарады.
    const preparing = room.status === 'preparing';
    const ready = !preparing && seated.length >= room.min_players;
    return (
      <BareScreen
        header={<TopBar onBack={() => setConfirmLeave(true)} backLabel={t('games.room.leave')} title={t('games.room.titleRoom', { title })} />}
        footer={
          preparing ? (
            <Button disabled loading>
              {t('games.prep.title')}
            </Button>
          ) : isHost ? (
            <Button disabled={!ready} loading={busy} onClick={() => void start()}>
              {ready ? t('games.start') : oneVsOne ? t('games.room.waitOpponent') : t('games.needPlayers', { n: room.min_players })}
            </Button>
          ) : (
            <Button disabled>{t('games.room.waitHost')}</Button>
          )
        }
      >
        <div className="flex flex-col gap-4 px-4 pb-5 pt-2">
          {preparing ? <Banner tone="info">{t('games.prep.text')}</Banner> : null}
          {room.join_code ? (
            <RoomCode code={room.join_code} hint={t('games.room.codeHint')} />
          ) : null}
          <PlayerGrid players={seated} max={room.max_players} meId={view.me.user_id} />
          {isHost && oneVsOne && (room.game_type === 'checkers' || room.game_type === 'battleship') ? (
            <section className="flex items-center gap-3 rounded-2xl border border-bl-line bg-white px-4 py-3.5">
              <span className="flex flex-1 flex-col gap-0.5">
                <span className="text-[15px] font-semibold">{t('games.room.noOpponent')}</span>
                <span className="text-[13px] text-bl-ink2">{t('games.room.playBot')}</span>
              </span>
              <ButtonLink to={`/games/new?game=${room.game_type}&mode=bot`} variant="secondary" size="sm" full={false}>
                {t('games.mode.bot')}
              </ButtonLink>
            </section>
          ) : null}
          {room.game_type === 'debate' ? (
            <p className="m-0 text-sm leading-[1.45] text-bl-ink2">{t('games.room.debateNote')}</p>
          ) : null}
          {MIN_PLAYERS_HINT[room.game_type] && !ready ? (
            <Banner tone="info">
              {MIN_PLAYERS_HINT[room.game_type]} {t('games.room.now', { n: seated.length, min: room.min_players })}
            </Banner>
          ) : null}
          {room.scope.labels.length ? <p className="m-0 text-[13px] text-bl-ink2">{t('games.room.topics', { list: room.scope.labels.join(', ') })}</p> : null}
          <ActionError message={error} />
        </div>
        <ConfirmSheet
          open={confirmLeave}
          onClose={() => setConfirmLeave(false)}
          title={isHost ? t('games.room.closeQ') : t('games.room.leaveQ')}
          description={isHost ? t('games.room.closeText') : t('games.room.leaveText')}
          cancelLabel={t('games.room.stay')}
          confirmLabel={isHost ? t('common.close') : t('exam.exit')}
          busy={busy}
          onConfirm={() => void leave()}
        />
      </BareScreen>
    );
  }

  if (room.status === 'finished') {
    const winner = results.find((r) => r.place === 1);
    const meWon = winner && winner.seat !== undefined && winner.seat === view.me.seat;
    return (
      <BareScreen
        header={<TopBar back="/games" backLabel={t('common.close')} title={FINISH_TITLE[room.game_type]} />}
        footer={
          <>
            <ButtonLink to={`/games/new?game=${room.game_type}${room.mode !== 'multi' ? `&mode=${room.mode}` : ''}`}>{t('games.room.again')}</ButtonLink>
            <ButtonLink to="/games" variant="secondary" size="md">
              {t('games.backToGames')}
            </ButtonLink>
          </>
        }
      >
        <div className="flex flex-col gap-[18px] px-4 pb-5 pt-2">
          {winner ? <h1 className="m-0 text-[28px] font-bold leading-[1.2]">{meWon ? t('games.youWon') : t('games.wins', { name: winner.name })}</h1> : null}
          {reason && FINISH_REASON[reason] ? <p className="m-0 text-sm text-bl-ink3">{FINISH_REASON[reason]}</p> : null}
          {results.length >= 3 ? <Podium rows={results} meSeat={view.me.seat} unit={scoreUnit(room.game_type)} /> : null}
          {results.length ? <ResultsTable rows={results} meSeat={view.me.seat} /> : null}
          {view.public ? <GameView view={view} act={act} busy={busy} /> : null}
          <p className="m-0 text-xs text-bl-ink2">{t('games.room.noGrade')}</p>
        </div>
      </BareScreen>
    );
  }

  return (
    <BareScreen
      header={
        <TopBar
          onBack={isPlayer ? () => setConfirmLeave(true) : () => navigate('/games')}
          backLabel={isPlayer ? t('games.room.leaveGame') : t('games.backToGames')}
          title={title}
        />
      }
    >
      <div className="flex flex-col gap-4 px-4 pb-6 pt-1">
        {view.public ? <GameView view={view} act={act} busy={busy} /> : <LoadingBlock rows={3} />}
        <ActionError message={error} />
        {view.me.left ? <Banner tone="info">{t('games.room.youLeft')}</Banner> : null}
      </div>
      <ConfirmSheet
        open={confirmLeave}
        onClose={() => setConfirmLeave(false)}
        title={t('games.room.leaveGameQ')}
        description={oneVsOne ? t('games.room.forfeit') : t('games.room.goesOn')}
        cancelLabel={t('auth.continue')}
        confirmLabel={t('exam.exit')}
        busy={busy}
        onConfirm={() => void leave()}
      />
    </BareScreen>
  );
}
