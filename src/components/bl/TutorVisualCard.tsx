// D105: textbook image chosen by the tutor (text-only selection, no vision tokens).
// Lazy-loaded .webp, type badge, title, click-to-zoom lightbox. No grade/page: those are textbook internals.

import { useState } from 'react';

import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import { useT, type MessageKey } from '@/i18n';
import { visualSrc, type TutorVisual } from '@/lib/tutor-api';

const IMAGE_MAX_HEIGHT = 260;
const MIN_CARD_WIDTH = 200;

const TYPE_KEYS: Record<string, MessageKey> = {
  map: 'tutor.visual.map',
  table: 'tutor.visual.table',
  diagram: 'tutor.visual.diagram',
  chart: 'tutor.visual.chart',
  portrait: 'tutor.visual.portrait',
  artifact: 'tutor.visual.artifact',
  scene: 'tutor.visual.scene',
  photo: 'tutor.visual.photo',
};

export default function TutorVisualCard({ visual }: { visual: TutorVisual }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const src = visualSrc(visual.url);
  const badge = TYPE_KEYS[visual.asset_type] ? t(TYPE_KEYS[visual.asset_type]) : visual.asset_type;
  const ratio = visual.width && visual.height ? `${visual.width} / ${visual.height}` : '4 / 3';
  // Card width follows the image: a portrait stays narrow, a map can use the whole bubble (no empty side bars).
  const maxWidth =
    visual.width && visual.height ? Math.max(MIN_CARD_WIDTH, Math.round((IMAGE_MAX_HEIGHT * visual.width) / visual.height)) : undefined;

  return (
    <figure
      className="mt-3 w-full overflow-hidden rounded-xl border border-bl-line bg-white whitespace-normal"
      style={{ maxWidth }}
    >
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={t('tutor.visual.zoom')}
        className="relative block w-full cursor-zoom-in border-0 bg-bl-bg p-0"
        style={{ aspectRatio: ratio, maxHeight: IMAGE_MAX_HEIGHT }}
      >
        <img
          src={src}
          alt={visual.title}
          loading="lazy"
          decoding="async"
          width={visual.width ?? undefined}
          height={visual.height ?? undefined}
          className="h-full w-full object-contain"
        />
        <span className="absolute left-2 top-2 rounded-full bg-bl-ink/80 px-2 py-0.5 text-[11px] font-semibold text-white">
          {badge}
        </span>
      </button>
      <figcaption className="px-3 py-2 text-[13px] leading-snug">
        <span className="block font-semibold text-bl-ink">{visual.title}</span>
      </figcaption>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-[min(96vw,1100px)] gap-2 p-3" aria-describedby={undefined}>
          <DialogTitle className="pr-8 text-base">{visual.title}</DialogTitle>
          <img src={src} alt={visual.title} decoding="async" className="max-h-[80vh] w-full object-contain" />
        </DialogContent>
      </Dialog>
    </figure>
  );
}
