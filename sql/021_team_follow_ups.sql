-- SEN-270. Apply after 010. Additive: one new function; nothing existing changes.
-- Sentra team operators open a follow-up from Wellbeing Insights with one click. Team operators are
-- an application allowlist, not org.org_users rows, so org.open_follow_up's officer check refuses them.
-- This function keeps every other rule of org.check_follow_up: the assignee is an active officer or
-- reviewer of the organization, the participant currently shares individual details with it, and the
-- note is 1-500 characters. The team operator is recorded as opened_by and as the first event's actor.
-- Like open_follow_up, only the sentra_followups role (held by the web app) can execute it; the app
-- calls it only for team operators.
begin;
create function org.open_follow_up_by_team(actor text, org text, pid text, assignee text, note text) returns bigint
language plpgsql security definer set search_path='' as $$
declare fid bigint;
begin
 if actor is null or length(btrim(actor)) = 0 then
  raise exception 'The team operator must be named.' using errcode='22023';
 end if;
 if pid is null then
  raise exception 'Team follow-ups are about one participant.' using errcode='22023';
 end if;
 -- The assignee stands in as the permitted actor, so the remaining rules are checked exactly as for officers.
 perform org.check_follow_up(assignee, org, pid, assignee, note, assignee);
 insert into org.follow_ups(org_id, participant_id, opened_by) values (org, pid, actor) returning follow_up_id into fid;
 insert into org.follow_up_events(follow_up_id, actor, status, assignee, note) values (fid, actor, 'open', assignee, btrim(note));
 return fid;
end $$;
revoke all on function org.open_follow_up_by_team(text,text,text,text,text)
 from public,anon,authenticated,sentra_viewer,sentra_collector;
grant execute on function org.open_follow_up_by_team(text,text,text,text,text) to sentra_followups;
commit;
