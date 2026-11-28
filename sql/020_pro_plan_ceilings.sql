-- SEN-179. Apply after 013 and 015, and before releasing code whose ceilings exceed 4.5 GB.
-- The project moved from Supabase Free to Pro on November 18, 2026. The owner approved internal
-- ceilings on November 28, 2026: monthly transfer 50 GB, below Pro's included 250 GB.
-- Only the ceiling bounds change; every baseline/reservation, freshness check, purpose list,
-- per-call cap and role restriction is kept exactly as in 013/015.
begin;
create or replace function collector_private.reserve_egress(amount bigint, ceiling bigint, purpose text) returns void
language plpgsql security definer set search_path='' as $$
begin
 if amount is null or ceiling is null or amount < 0 or ceiling <= 0 or ceiling >= 250000000000
 then raise exception 'invalid budget'; end if;
 if purpose is null or purpose not in ('collector','viewer','tiers','backup','verify','processing','enrollment','followups','operations')
 then raise exception 'invalid egress purpose'; end if;
 update collector_private.egress_budget set reserved_bytes=reserved_bytes+amount
 where month=date_trunc('month',now())::date and verified_at > now()-interval '7 days'
 and baseline_bytes+reserved_bytes+amount < ceiling;
 if not found then raise exception 'capacity_stop: egress baseline missing, stale or exhausted'; end if;
 insert into collector_private.egress_purposes values(date_trunc('month',now())::date,purpose,amount)
 on conflict on constraint egress_purposes_pkey do update
 set reserved_bytes=collector_private.egress_purposes.reserved_bytes+excluded.reserved_bytes;
end $$;

create or replace function public.sentra_reserve_viewer_egress(amount bigint,ceiling bigint,purpose text) returns void
language plpgsql security definer set search_path='' as $$
begin
 if session_user <> 'sentra_viewer' then raise exception 'access denied'; end if;
 if amount is null or ceiling is null or amount<0 or amount>100000000 or ceiling>50000000000
 then raise exception 'invalid viewer budget'; end if;
 if purpose is null or purpose not in ('viewer','tiers','processing') then raise exception 'invalid viewer purpose'; end if;
 perform collector_private.reserve_egress(amount,ceiling,purpose);
end $$;
commit;
