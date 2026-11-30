-- Phase 9 follow-up: the contents of answer elements (source panels, tables, CSV, charts), so a
-- reopened conversation shows them again. Served only to the thread's owner (ui/files.py).
create table app.files (
    object_key text primary key,        -- threads/<thread id>/files/<element id>
    mime text not null,
    data bytea not null,
    created_at timestamptz not null default now()
);
