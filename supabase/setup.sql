-- Swiss Cube Grid leaderboard: run this once in Supabase → SQL Editor → New query → Run.
-- Safe to run again: it only creates what's missing and replaces the functions.
--
-- How cheating is prevented:
--   * The website never sends a score. It sends the 9 picked cubers; the database looks up
--     each pick in `answers` (uploaded by the GitHub workflow) and works out the score itself.
--   * Nobody can read `answers` or write to `scores` directly (row level security, no policies).
--     The only way in is the two functions below.
--   * One entry per device per day, and only for today's grid (±1 day for time zones).

create table if not exists public.answers (
  day       int      not null,                      -- grid number - 1 (day 0 = 2 Dec 2026)
  cell      smallint not null check (cell between 0 and 8),
  person_id text     not null,                      -- WCA ID
  points    smallint not null check (points between 0 and 100),
  primary key (day, cell, person_id)
);
alter table public.answers enable row level security;

create table if not exists public.scores (
  id         bigint generated always as identity primary key,
  day        int         not null,
  device     uuid        not null,
  nickname   text        not null check (char_length(nickname) between 2 and 20),
  score      int         not null,
  solved     smallint    not null,
  guesses    smallint    not null,
  picks      text[]      not null,
  created_at timestamptz not null default now(),
  unique (day, device)
);
alter table public.scores enable row level security;
create index if not exists scores_day_score on public.scores (day, score desc);

revoke all on public.answers, public.scores from anon, authenticated;
-- The GitHub workflow uploads answers with the project's secret key (service_role).
grant select, insert, update, delete on public.answers to service_role;
grant select on public.scores to service_role;

-- Submit a finished game. Returns the score the server calculated, the player's rank and the number of players.
create or replace function public.submit_result(p_day int, p_device uuid, p_nickname text, p_picks text[], p_guesses int)
returns table (out_score int, out_rank int, out_players int)
language plpgsql security definer set search_path = public as $$
declare
  v_today  int  := ((now() at time zone 'Europe/Zurich')::date - date '2026-12-02');
  v_nick   text := btrim(regexp_replace(coalesce(p_nickname, ''), '\s+', ' ', 'g'));
  v_score  int  := 0;
  v_solved int  := 0;
  v_pts    int;
begin
  if p_day is null or p_day not between v_today - 1 and v_today + 1 then
    raise exception 'This grid is no longer open for the leaderboard';
  end if;
  if char_length(v_nick) not between 2 and 20 then
    raise exception 'Nickname must be 2 to 20 characters';
  end if;
  if p_picks is null or coalesce(array_length(p_picks, 1), 0) <> 9 then
    raise exception 'Invalid result';
  end if;
  if p_guesses is null or p_guesses not between 0 and 11 then
    raise exception 'Invalid result';
  end if;
  if (select count(x) from unnest(p_picks) x) <> (select count(distinct x) from unnest(p_picks) x) then
    raise exception 'Invalid result';
  end if;
  if not exists (select 1 from answers where day = p_day) then
    raise exception 'Leaderboard is not ready for this grid yet';
  end if;

  for i in 1..9 loop
    if p_picks[i] is not null then
      v_pts := null;
      select a.points into v_pts from answers a
       where a.day = p_day and a.cell = i - 1 and a.person_id = p_picks[i];
      if v_pts is null then
        raise exception 'Invalid result';
      end if;
      v_score  := v_score + v_pts;
      v_solved := v_solved + 1;
    end if;
  end loop;
  if p_guesses < v_solved then
    raise exception 'Invalid result';
  end if;

  insert into scores (day, device, nickname, score, solved, guesses, picks)
  values (p_day, p_device, v_nick, v_score, v_solved, p_guesses, p_picks)
  on conflict (day, device) do nothing;   -- first submission of the day counts

  return query
    select s.score,
           (select count(*)::int + 1 from scores o where o.day = p_day and o.score > s.score),
           (select count(*)::int from scores o where o.day = p_day)
      from scores s
     where s.day = p_day and s.device = p_device;
end $$;

-- Today's leaderboard (no picks, so it never spoils answers).
create or replace function public.leaderboard(p_day int, p_limit int default 50)
returns table (out_rank int, out_nickname text, out_score int, out_solved smallint, out_guesses smallint, out_players int)
language sql stable security definer set search_path = public as $$
  select rank() over (order by s.score desc)::int,
         s.nickname, s.score, s.solved, s.guesses,
         (count(*) over ())::int
    from scores s
   where s.day = p_day
   order by s.score desc, s.guesses asc, s.created_at asc
   limit least(greatest(coalesce(p_limit, 50), 1), 100);
$$;

-- A device's own result for a day (to show "You're #14 of 87" when coming back later).
create or replace function public.my_result(p_day int, p_device uuid)
returns table (out_score int, out_rank int, out_players int)
language sql stable security definer set search_path = public as $$
  select s.score,
         (select count(*)::int + 1 from scores o where o.day = p_day and o.score > s.score),
         (select count(*)::int from scores o where o.day = p_day)
    from scores s
   where s.day = p_day and s.device = p_device;
$$;

revoke all on function public.submit_result(int, uuid, text, text[], int) from public;
revoke all on function public.leaderboard(int, int) from public;
revoke all on function public.my_result(int, uuid) from public;
grant execute on function public.submit_result(int, uuid, text, text[], int) to anon, authenticated;
grant execute on function public.leaderboard(int, int) to anon, authenticated;
grant execute on function public.my_result(int, uuid) to anon, authenticated;
