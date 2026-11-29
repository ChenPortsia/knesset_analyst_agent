-- Phase 9: UI users, usage, feedback, and Chainlit's chat history (threads, steps, elements),
-- all in schema `app`, owned by ui_app (`knesset migrate` runs *_app.sql files as ui_app).

create table app.users (
    user_id bigint generated always as identity primary key,
    email text not null unique,
    display_name text not null,
    password_hash text not null,  -- argon2
    role text not null default 'member' check (role in ('admin', 'member')),
    daily_question_limit int not null,
    monthly_budget_usd numeric(8, 2) not null,
    active boolean not null default true,
    created_at timestamptz not null default now()
);

create table app.usage (
    user_id bigint not null references app.users,
    day date not null,
    questions int not null default 0,
    tokens_in bigint not null default 0,
    tokens_out bigint not null default 0,
    cost_usd numeric(10, 5) not null default 0,
    primary key (user_id, day)
);

create table app.feedback (
    id bigint generated always as identity primary key,
    user_id bigint references app.users,
    thread_id text not null,
    message_id text not null unique,
    trace_id text,
    rating smallint not null check (rating in (-1, 1)),
    comment text,
    created_at timestamptz not null default now()
);

-- Chainlit's data layer (chainlit.data.chainlit_data_layer), names and columns as it queries them
create table app."User" (
    id text primary key,
    identifier text not null unique,
    metadata jsonb not null default '{}',
    "createdAt" timestamp not null default now(),
    "updatedAt" timestamp not null default now()
);

create table app."Thread" (
    id text primary key,
    "createdAt" timestamp not null default now(),
    "updatedAt" timestamp not null default now(),
    "deletedAt" timestamp,
    name text,
    metadata jsonb not null default '{}',
    tags text[] not null default '{}',
    "userId" text references app."User" on delete cascade
);
create index on app."Thread" ("userId", "updatedAt" desc);

create table app."Step" (
    id text primary key,
    "createdAt" timestamp not null default now(),
    "updatedAt" timestamp not null default now(),
    "parentId" text references app."Step" on delete cascade,
    "threadId" text references app."Thread" on delete cascade,
    input text,
    metadata jsonb not null default '{}',
    name text,
    output text,
    type text not null,
    "showInput" text default 'json',
    "isError" boolean default false,
    "startTime" timestamp not null default now(),
    "endTime" timestamp not null default now()
);
create index on app."Step" ("threadId", "startTime");

create table app."Element" (
    id text primary key,
    "createdAt" timestamp not null default now(),
    "updatedAt" timestamp not null default now(),
    "threadId" text references app."Thread" on delete cascade,
    "stepId" text not null references app."Step" on delete cascade,
    metadata jsonb not null default '{}',
    mime text,
    name text not null,
    "objectKey" text,
    url text,
    "chainlitKey" text,
    display text,
    size text,
    language text,
    page int,
    "autoPlay" boolean,
    "playerConfig" jsonb,
    props jsonb default '{}'
);
create index on app."Element" ("stepId");

create table app."Feedback" (
    id text primary key,
    "createdAt" timestamp not null default now(),
    "updatedAt" timestamp not null default now(),
    "stepId" text not null references app."Step" on delete cascade,
    name text not null,
    value double precision not null,
    comment text
);
