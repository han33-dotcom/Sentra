-- SEN-270. Apply after 021. Additive: one nullable column and one function; nothing existing changes.
-- Follow-ups move through five stages (docs/follow-ups.md): flagged, recheck, talk, physician, resolved.
-- Each move is a new event (the history stays append-only) carrying its stage and the matching status:
-- flagged is open, recheck/talk/physician are ongoing, resolved is resolved. Earlier events have no stage.
-- Officers and the current assignee move their organization's follow-ups under org.check_follow_up's rules.
-- Team operators (an application allowlist, not org.org_users rows, as in 021) move any follow-up; for them
-- the current assignee stands in as the permitted actor, so the consent, assignee and note rules still apply.
-- The assignee does not change. Only the sentra_followups role (held by the web app) can execute it.
begin;
alter table org.follow_up_events add column stage text
 check (stage is null or stage in ('flagged','recheck','talk','physician','resolved'));

create function org.set_follow_up_stage(actor text, fid bigint, new_stage text, note text, by_team boolean)
 returns void language plpgsql security definer set search_path='' as $$
declare f org.follow_ups; holder text; new_status text;
begin
 if actor is null or length(btrim(actor)) = 0 then
  raise exception 'The person moving the follow-up must be named.' using errcode='22023';
 end if;
 new_status := case new_stage when 'flagged' then 'open' when 'resolved' then 'resolved'
                when 'recheck' then 'ongoing' when 'talk' then 'ongoing' when 'physician' then 'ongoing' end;
 if new_status is null then
  raise exception 'Stage must be flagged, recheck, talk, physician or resolved.' using errcode='22023';
 end if;
 select * into f from org.follow_ups where follow_up_id=fid for update;
 if not found then
  raise exception 'Follow-up not found.' using errcode='42501';
 end if;
 select e.assignee into holder from org.follow_up_events e where e.follow_up_id=fid
  order by e.event_id desc limit 1;
 perform org.check_follow_up(case when by_team then holder else actor end, f.org_id, f.participant_id,
                             holder, note, holder);
 insert into org.follow_up_events(follow_up_id, actor, status, assignee, note, stage)
  values (fid, actor, new_status, holder, btrim(note), new_stage);
end $$;
revoke all on function org.set_follow_up_stage(text,bigint,text,text,boolean)
 from public,anon,authenticated,sentra_viewer,sentra_collector;
grant execute on function org.set_follow_up_stage(text,bigint,text,text,boolean) to sentra_followups;
commit;
