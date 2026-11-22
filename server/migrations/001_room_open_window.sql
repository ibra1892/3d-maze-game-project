-- Rooms get an opening window: students can only start a game between starts_at and ends_at.
-- Run this once in Supabase > SQL Editor.
--
-- Rooms created before this change keep NULL in both columns and stay open
-- until the teacher sets a window for them on the teacher page.

alter table rooms add column if not exists starts_at timestamptz;
alter table rooms add column if not exists ends_at timestamptz;

alter table rooms drop constraint if exists rooms_open_window_check;
alter table rooms add constraint rooms_open_window_check
    check (starts_at is null or ends_at is null or ends_at > starts_at);
