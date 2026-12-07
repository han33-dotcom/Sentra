# HSE logs and combined wellbeing insights

Branch `feat/hse-wellbeing-insights`. This document records the research behind the feature, what
the wearable data can and cannot support, and the design that follows from both. It is the reference
for the rules in `src/sentra/hse/rules.json`.

Wellness and fitness-for-shift language only. Nothing here is a medical assessment or a diagnosis, and
every rule threshold is **v0, pending the project's expert sign-off**, like `processing/thresholds.json`.

## 1. What HSE departments already record by hand

Desk research (December 2026). Sources are listed at the end. Field lists vary by company and
jurisdiction; the ones below are the common core, cut to what an insight can use.

| Record | Usually kept as | Fields that matter for insights | Kept here? |
|---|---|---|---|
| Worker register / site induction | Induction register, ID cards, subcontractor lists | Badge or employee ID, name, trade, employer or subcontractor, site | Yes: **Workers** |
| Time and attendance | Sign-in/out sheets, timesheets, turnstile or payroll exports | Date, start, end, overtime | Yes: **Shifts**. Hours this week and consecutive days are derived, never typed |
| Permits to work | Permit register (permit number, type, date/time valid, location, issuer, holder, sign-off) | Date, task/permit type, risk level | Yes: **Tasks & permits**. Permit number, location and issuer are optional extras |
| Training and competence | Training matrix (card or certificate type, number, issue date, expiry) | Certificate type, expiry date | Yes: **Training** |
| Incidents and near misses | Accident book, near-miss cards, incident register | Date, type (incident / near miss), severity, short description | Yes: **Incidents** |
| Fitness for work | Occupational-health outcome sent to the employer | Fit / fit with restrictions / unfit only | Yes: **Fitness for work**, three values only |
| Toolbox talks, inspections, audits | Attendance sheets, checklists | Not tied to one person's day | No |

Findings that shaped the model:

- **Permits follow the hazard, not the trade.** The categories that recur in every permit system are
  work at height, confined space, hot work, electrical / energy isolation, lifting operations and
  excavation. One worker can hold several permits on one day (a welder in a tank needs hot work and
  confined space). So a task row is per worker, per day, per task type, and several are allowed.
- **Fitness for work is an outcome, not a record of health.** Occupational-health guidance is that the
  employer receives fit, fit with modifications, or unfit, and no diagnosis. The model has exactly
  these three values and no free-text field next to them.
- **Near-miss forms should be short.** Over-required forms reduce reporting. An incident row needs only
  date, type, severity and a short description.
- **Hours come from the attendance record.** HSE's good-practice guidance on shift work: limit
  consecutive work days to 5–7, avoid weeks over about 50 hours, keep at least 12 hours between shifts,
  and add no overtime to 12-hour shifts. These are the defaults for the hours rules below; the rail
  regulator flags more than 13 consecutive shifts without a 48-hour break.

## 2. Why combining them is the useful part

- Fatigue risk management (FRMS) separates **likelihood** of fatigue (prior sleep, sleep opportunity,
  hours) from the **consequence** of a fatigue-related error (what task the person is doing). Roster
  compliance alone does not show whether someone is fatigued.
- Crossrail used wrist-worn sleep data with rosters; occupational-health staff used it to change shift
  patterns and reported improved sleep and less on-duty fatigue risk.
- Collecting physiological data on its own does little; it has to sit inside the existing safety
  management process.

Sentra's mapping: the **wearable** says whether a person is below their own normal (sleep, recovery);
**shifts** add hours and consecutive days; **permits** add the consequence (high-risk task); **incidents**
and **training** add context; **fitness for work** is the manager's own status. A rule fires only when
two of these line up, which is what keeps the list short.

## 3. What our wearable data can support

From the existing pipeline (`processing/pipeline.py`, `processing/board.py`, `docs/processing.md`).
The insight layer reads the published board (`board.json`) and nothing else.

| Board field | Fitbit | WHOOP | Personal baseline in the board | Plain phrase |
|---|---|---|---|---|
| Sleep duration (`sleep`) | Yes | Yes | `sleep_b`, `sleep_z` | "sleeping less than usual" |
| Resting heart rate (`rhr`) | Yes | Yes | `rhr_b`, `rhr_z` | part of "recovery lower than their normal" |
| HRV (`hrv`) | Yes | Yes | `hrv_b`, `hrv_z` | part of "recovery lower than their normal" |
| Heart rate during sleep (`sleep_hr`) | 4 of 5 people | No | `sleep_hr_b` only (no z in the board) | not used by the rules |
| Breathing rate, skin temperature | Yes | Yes | base only | not used (shown on Health Data only) |
| Steps, wear time | Yes | No | `steps_b` | not used by rules; wear explains gaps |
| WHOOP recovery, strain, SpO2 | No | Yes | none | Health Data only |
| Board flags (`f`) | short sleep, RHR up, HRV down, sleep HR up (2 robust z, 6 h sleep) | same | — | reused as "clearly below normal" |

Constraints that the design respects:

- **Own normal already exists.** Each day's baseline is the median of the person's previous 28 days
  (needs 7 days with data); z = (value − median) / robust spread. Today is never in its own baseline.
  The insight layer reuses these; it does not compute a second baseline. When the board has no
  baseline for the core measures, the worker is **"still learning this worker's normal"**.
- **One-day delay.** Collection runs at 00:00 Beirut and the board at 01:30. Sleep is dated by the wake
  day. A morning shift therefore sees data **through yesterday**. Every insight says which day its data
  is from, and HSE records are matched to the insight date (today), not the data day.
- **Missing is missing.** A day without readings counts as no information, never as "fine" and never
  as "declining". Several missing days stop a streak from being claimed.
- **No new measurement.** Heat, location, real-time heart rate and activity-level data are not
  collected or are on request only; no rule uses them. Blood pressure and ECG are not collected.
- **Devices differ.** WHOOP has no steps or sleeping HR; Fitbit has no recovery score. Rules use only
  sleep, resting HR and HRV, which both devices provide.

## 4. Design

### Data model (`src/sentra/hse/store.py`, SQLite)

`sites`, `workers` (badge ID, name, trade, subcontractor, site, wearable code = the board's participant
ID), `shifts` (date, start, end, overtime hours), `tasks` (date, task type, risk level, optional permit
number), `trainings` (type, expiry), `incidents` (date, type, severity, description), `fitness` (date,
fit / restricted / unfit), `insights` (worker, date, priority, factors JSON, text, source) and `feedback`
(insight, verdict, when). Every log row links to a worker and a site. The store is a local SQLite file
(`SENTRA_WEB_HSE_DB`), not the Supabase database: no migration or new database role is needed, and HSE
records stay apart from health data. The worker name never leaves this store.

### Layer 1: wellbeing vs own normal (`baseline.py`)

For each board day: `score = mean(sleep_z, −rhr_z, hrv_z)` over the values present (each clipped to
±3). A day is **below normal** when the score ≤ `below_normal_score` (−1.0), when one measure on its own is
clearly off (≤ −`single_measure_z`, 1.5, in the "worse" direction), or when the board raised one of its own flags. Per worker on the latest data day: state (`doing_well`, `below_normal`, `learning`,
`no_recent_data`), the streak of consecutive below-normal days ending on the latest data day, how many
of the last 7 data days were below, and the plain reasons ("sleeping less than usual", "recovery lower
than their normal"). Workers whose latest day has no baseline for at least two of the three measures,
or with fewer than `min_days_with_data` days, are **learning**.

### Layer 2: combined rules (`rules.py`, thresholds in `rules.json`)

| Rule | Fires when | Priority |
|---|---|---|
| `decline_high_risk` | Below normal on the latest data day AND a high-risk task on the insight date | High |
| `unfit_high_risk` | Fitness status restricted or unfit AND a high-risk task on the insight date | High |
| `expired_cert_high_risk` | High-risk task whose required certificate is missing or expired | High |
| `expiring_cert_high_risk` | High-risk task whose required certificate expires within 14 days | Low |
| `decline_long_hours` | Below normal for ≥ 3 days AND (≥ 50 h in the last 7 days OR ≥ 7 consecutive days worked) | Medium |
| `decline_after_incident` | Below normal AND an incident or near miss in the last 14 days | Medium |
| `long_hours` | ≥ 50 h in 7 days or ≥ 7 consecutive days, wellbeing not below normal | Low |
| `decline_only` | Below normal for ≥ 2 days, no HSE factor | Low |

One insight per worker per date: the triggered rules are merged, the highest priority wins, and every
factor (rule, measured value, threshold) is stored with the insight. Ranking: priority, then number of
factors, then streak length. The page shows at most `max_cards` (7). "Need attention" = high or medium;
"to watch" = low; "doing well" = assessed and nothing fired; "still learning" is shown separately.

### Layer 3: plain language (`explain.py`)

Only derived, de-identified phrases go to the model, for example
`["sleep shorter than usual for 3 nights", "62 hours worked in the last 7 days", "confined space task today"]`
plus the priority. No name, badge, site, participant code, date or raw reading. The model must return
JSON: one sentence, 2–3 reasons, and one action from a fixed list (check in, pair up, extra break,
reassign, renew certificate, review hours). The answer is checked: wrong shape, an unknown action, or any
medical word (diagnosis, disease, illness, condition, symptom, medical, clinical, disorder, heart,
cardiac, HRV, bpm) → the template text is used instead. Templates are also used when no API key is set
or the call fails, so the page never depends on the model. Results are cached per feature set.

### Feedback

Each card has Useful / Not relevant / Action taken. Feedback is stored with the insight and its factors,
so thresholds can be tuned later by counting verdicts per rule.

### Pages (light design)

- **Wellbeing Insights** (`/hse/insights`): one screen with no scrolling on a laptop or desktop (from
  1100 × 640 px; phones and small windows scroll). Left: the top 4 insights as full cards (sentence,
  reasons, action, follow-up status with a one-click Follow up button that opens a follow-up for the
  participant's organization ([follow-ups](follow-ups.md), migration 021), a 14-day strip of the worker against their own
  normal), then the rest as one-line rows. When the cards fit on one row (0-2 cards), a **Recent signals**
  list follows: the board's own signals (short sleep, resting heart rate or overnight heart rate higher,
  recovery lower) for this site's workers over the last 7 days, one box per person, newest first, in plain
  words. Each box shows the person's follow-up stage (open or in progress, and who has it) and the same
  one-click Follow up as the cards; its note lists the signals by name and day count. With two
  rows of cards it is left out so the page stays one screen; the cards already carry each person's
  reasons. Pages have no description under their title. Right: a status ring (need attention, to watch, doing well, not enough data) with high-risk
  tasks today, long-hours workers and follow-ups in progress; bars of how many workers were below their own normal
  on each of the last 14 days (counts only); and every worker at the site as a coloured dot. No coloured
  card borders: colour appears only in status dots and charts. The wellness notice sits in the sidebar.
- **Worker** (`/hse/workers/<id>`): wellbeing vs own normal over 28 days as one simple line around a
  "their normal" band, with shifts, high-risk tasks and incidents on the same timeline. No raw numbers.
- **Health Data** (`/hse/health`): the raw board values per worker. The only page with numbers. Team
  operators only, as with the existing raw-data pages.
- **HSE Logs** (`/hse/logs`): a form per log type, CSV/Excel import with row-level errors, a template
  per log type.

### One app (merged with the deployed pages)

The deployed main pages stay as they are in content (Sites, Dashboard, Wellness board, Follow-ups,
Reports, Raw data) and take the same light look: white cards, soft shadows, no coloured borders, the
system font. One sidebar on every page: Wellbeing Insights, HSE Logs, then the deployed pages, then
"Detail" (Health Data, Raw data). The HSE links appear only for people allowed to open them (team
operators; officers only when demo data is on). The Wellness board keeps its own page and is re-coloured
by `embedded.LIGHT_BOARD`. The Sites map stays a dark night-map, as a feature picture.

Expanded views explain themselves in plain words for a manager with no medical background: each Reports
preview section opens with "How to read this" (`reportpage.READ`), and each expanded Dashboard chart has
"How to read this chart" (`dashboard.READ_CHART`) under "What this measures". The downloads (PDF and
Markdown) are unchanged.

### Demo data

`demo.py` writes 2 sites and 20 synthetic workers with shifts, permits, training, incidents and fitness
statuses, and a synthetic board built by the real pipeline steps (`pipeline.baselines`,
`pipeline.flags`, `board.payload`) from generated daily values that only use fields our devices return
(half Fitbit, half WHOOP; WHOOP has no steps or sleeping HR; some days missing). Scenarios cover every
rule plus doing-well and still-learning workers. Demo values are labelled synthetic. Real participants
are never given demo names or HSE records.

## Sources

- Designing Buildings, [Construction site records and registers](https://www.designingbuildings.co.uk/wiki/Construction_site_records_and_registers)
- CITB, [Permit to work](https://www.citb.co.uk/media/2dzpr4f0/permit-to-work.pdf); HSE Blog, [Types of permit to work](https://www.hseblog.com/the-different-types-of-the-permits/)
- HSE, [Managing shift work (HSG256)](https://hse.gov.uk/pubns/books/hsg256.htm); HSE, [Good practice guidelines on shift rosters](https://www.hse.gov.uk/humanfactors/topics/good-practice-guidelines.htm); HSE, [Fatigue](https://www.hse.gov.uk/humanfactors/topics/fatigue.htm); HSE, [RR446 fatigue/risk index](https://www.hse.gov.uk/Research/rrhtm/rr446.htm)
- ORR, [Managing rail staff fatigue](https://www.orr.gov.uk/managing-rail-staff-fatigue)
- Crossrail Learning Legacy, [Workforce fatigue risk management using wearable technology](https://learninglegacy.crossrail.co.uk/documents/workforce-fatigue-risk-management-using-wearable-technolgy/)
- Exponent, [Tired occupational injuries](https://www.exponent.com/article/tired-occupational-injuries); Safe Work Australia, [Fatigue in construction](https://www.safeworkaustralia.gov.au/duties-tool/construction/hazards-information/fatigue)
- OSHA, [Near miss report form template](https://www.osha.gov/sites/default/files/2021-07/Template%20for%20Near%20Miss%20Report%20Form.pdf); MangoApps, [Construction near-miss form](https://www.mangoapps.com/templates/forms/construction-near-miss-reporting-form)
- UK DWP, [Fit note guidance for employers](https://www.gov.uk/government/publications/fit-note-guidance-for-employers-and-line-managers/getting-the-most-out-of-the-fit-note-guidance-for-employers-and-line-managers); CCOHS, [Fit to work](https://ccohs.gc.ca/oshanswers/psychosocial/fit_to_work.html)
