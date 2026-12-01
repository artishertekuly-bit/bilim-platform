-- Security audit M3 (2026-12-01): size and type limits on the public storage buckets, own-folder uploads.
--
-- `avatars` and `lesson-media` were public with no size limit and any MIME type, so a signed-in user could
-- host HTML or SVG (script) files and large blobs on the project's storage domain. Types are listed
-- explicitly instead of `image/*`, because `image/*` lets SVG through. The web client uploads only
-- re-encoded JPEG avatars (largest stored object today: ~80 KB) and nothing to `lesson-media` or
-- `course-thumbnails`, so these limits do not change any current flow.

update storage.buckets
set file_size_limit = 5 * 1024 * 1024,
    allowed_mime_types = array['image/jpeg', 'image/png', 'image/webp']
where id = 'avatars';

update storage.buckets
set file_size_limit = 10 * 1024 * 1024,
    allowed_mime_types = array['image/jpeg', 'image/png', 'image/webp', 'image/gif']
where id = 'lesson-media';

-- course-thumbnails already has a 10 MB limit and jpeg/png/webp; this policy let teachers upload into any
-- folder, bypassing "course thumbnails insert own folder".
drop policy if exists "Teachers upload thumbnails" on storage.objects;

-- lesson-media: teachers and admins upload only into their own folder (`<uid>/...`), like the other buckets.
drop policy if exists "Teachers upload lesson media" on storage.objects;
create policy "Teachers upload lesson media" on storage.objects
  for insert to authenticated
  with check (
    bucket_id = 'lesson-media'
    and (storage.foldername(name))[1] = (select auth.uid())::text
    and (public.has_role((select auth.uid()), 'teacher'::public.app_role)
         or public.has_role((select auth.uid()), 'admin'::public.app_role))
  );
