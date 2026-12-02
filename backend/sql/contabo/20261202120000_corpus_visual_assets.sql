-- corpus.visual_assets: оқулық суреттерінің метадерегі (D105). Тек Contabo (RAG_DATABASE_URL), Supabase-ке ЕМЕС.
-- Идемпотентті: қайта іске қосуға болады. Импорт: scripts/ingest_visual_assets.py.
create table if not exists corpus.visual_assets (
  id                text primary key,
  subject           text not null check (subject in ('kz_history', 'world_history')),
  book              text not null,
  page              int,
  chapter           text,
  paragraph         text,
  asset_type        text not null,
  pedagogical_value text not null default 'essential',
  title             text not null,
  md_anchor         text,
  entities          text[] default '{}',
  chunk_id          text,
  match_method      text,
  webp_rel_path     text not null,
  width             int,
  height            int,
  updated_at        timestamptz default now()
);

create index if not exists visual_assets_subject_chunk_idx on corpus.visual_assets (subject, chunk_id);
create index if not exists visual_assets_subject_book_paragraph_idx on corpus.visual_assets (subject, book, paragraph);
