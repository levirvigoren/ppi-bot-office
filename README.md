# Picture Perfect Installation — a Grok bot team for a field contractor

Picture Perfect Installation (PPI) buries cable and fiber drops in Utah. Levi Vigoren has owned the company since 1998. He is a contractor who builds with Grok.

The crews are in the field. The office work around them is a live spreadsheet, a day's routes, truck locations, locate tickets, weather, new jobs from AT&T, Xfinity, and Connext, payroll, and billing. That work was drowning a small staff. Over the last month Levi stood up a team of Grok bots to run it, with a private codebase behind them.

This folder is a sanitized showcase of that system. It is meant to be copied into its own public repository. Live jobs, crew records, and credentials stay in the private build.

## The bot team

Five bots. Each working bot talks to Levi in its own chat. The coordinator started as **Boss**. On December 6, 2026 that bot became **Chief of Staff**.

| Bot | What it owns |
|---|---|
| **Field** | The live crew day. Status on the tracker, closeouts, forms, and the end-of-day cover-sheet check. |
| **Routes** | The daily route map, applying a submitted route to the tracker and to Jobber, end-of-day row moves, Blue Stakes locate checks, weather, and the map worker. |
| **Office** | The company inbox, new job intake, damage claims, the end-of-day spreadsheet for the office, payroll, and a short evening rollup to Levi. |
| **Billing** | The nightly billing pass on closed AT&T work (the tracker calls that section Fugal). Invoice drafts and utility daily reports. Xfinity and Connext billing stays with the office for now. |
| **Chief of Staff** | Writes Levi's rules into the other bots. No field work, no inbox, no billing, no daily handoff. |

Customer and locator text replies exist as skills and are paused until Levi turns them back on. The bots send no email or text to customers or crews. Invoices stay drafts until Levi says to send them. Utility daily reports are drafted and are never submitted by a bot. Locate checks read ticket dates on the tracker. Calling in a Blue Stakes ticket stays with a person.

## How they coordinate

Ordinary work moves through files, locks, and webhooks. A bot messages another bot only when a blocker cannot wait.

1. **Submit.** The route map posts the submitted day to Routes. Routes applies it. The other bots leave Submits alone.
2. **A visit finishes, or a truck starts a trip.** Jobber and Bouncie post to the map worker. The worker updates truck status and can write a tracker close from a Jobber close. Field handles the jobs the automation flags, skips, or fails.
3. **End of day.** Field writes day-done files, including whether cover sheets are verified. Office sends the end-of-day spreadsheet to the office only after that verification, then writes a "sent" file. Routes moves leftover rows and publishes a blank map for the next day only after that file exists.
4. **Billing.** Office staff move completed jobs into the billing section. Billing's nightly pass takes the rows that landed there, plus any Levi put there himself.
5. **Anything else for another bot.** One line appended to that bot's handoff file: date, job number and address, what happened, who wrote it. The recipient reads the file at the start of every turn and deletes the line when the item is done.

### One writer on the tracker

The live workbook is **PPI Master Tracker.xlsx** on the company OneDrive. The working sheet is **All Drop Work**. Job number is column B. Service address is column C. Crew is column T. Status is column U (`DRIVING`, `On Site`, `Routed`, `CLOSED`, `NTR`, `Held`).

Row moves have a single writer. The bot takes a file lock and a lock on the map worker, moves the rows, and releases both. Small cell edits, such as a status or a daily id, may overlap. Every edit re-finds the row by job number and full address immediately before the write. The cell must still hold the expected previous value. A formula is left alone. A job is cut from one place and inserted in another. A damage claim is the case where a row is copied.

Office Scripts do the sheet edits. The script checks every planned row first and aborts with the sheet unchanged if a row is missing, ambiguous, or the crew and status do not match. The newer sort script orders a whole day section in one sort, then checks that no row was lost or duplicated.

## Integrations

| System | Role |
|---|---|
| **Jobber** | Visits, forms, closeouts, and invoice drafts. The map worker proxies the GraphQL API. Jobber's own route optimization is unused. Notifications stay off. |
| **Bouncie** | Truck GPS and trips, for crew status and for payroll evidence. |
| **Microsoft 365 / OneDrive** | The live tracker and the payroll sheet, through Microsoft Graph and Office Scripts. |
| **Company email** | Intake, the end-of-day spreadsheet, and payroll. Internal mail goes out from the company inbox. |
| **Cloudflare Pages** | The route map, saved submissions, the webhook relay, and placement of route order into Jobber. |
| **Cloudflare cron worker** | Every 5 minutes it asks the map worker to check action-required items and closes. It holds no Jobber, GPS, or Graph credentials. |
| **Weather and road conditions** | Forecasts for the areas that have open jobs. Levi hears about snow, heavy rain, high wind, or extreme cold. A road-conditions layer on the map uses a key from the environment. |
| **Blue Stakes / 811** | Locate legal dates and expirations, read from the tracker. |

The bots and their scheduled runs live on Levi's Grok Bot account. The map, the webhooks, and the 5-minute tick live on Cloudflare. Tokens and workbook ids are environment variables. Write routes fail closed when the token is unset. A per-person sign-in gate for the map ships off until it is switched on. Webhooks use their own tokens.

On Submit, the map worker places each crew's existing Jobber visits in the submitted order, spread evenly from 8:00 AM to 6:00 PM Mountain time. Those times exist so the stops stay in order. A visit that is clocked in, invoiced, or already in progress is left alone. The reorder script in this folder is the fallback: it rebuilds a clean Anytime visit, verifies the copy, and only then deletes the old one. It is a dry run until someone passes both confirm flags.

Crew status uses today's Jobber visit order plus GPS. A trip start marks the next open job `DRIVING`. A trip that ends within about 1,000 feet of a job marks it `On Site`. The cover sheet and Jobber win when GPS disagrees. The automation's default mode is dry: it logs, and a live tracker write requires an explicit switch.

## A typical day

Times are America/Denver, Monday through Saturday.

| Time | Bot | What happens |
|---|---|---|
| 7:00 AM | Routes | Locate check (read-only) and the weather for today and tomorrow. |
| 7:00 AM | Field | First full status pass. |
| Hourly, 7:00 AM–7:00 PM | Field | Status and action-required backstop. Completed visits also arrive by webhook. |
| Hourly, 7:00 AM–7:00 PM | Office | Inbox, intake, damages, payroll, and the end-of-day spreadsheet once cover sheets are verified. |
| 7:00 AM, 12:00 PM, 5:00 PM | Routes | Rebuild the map when the tracker or the routes changed. A Submit still applies as soon as it arrives. |
| 6:30 PM | Field | Final check: trucks, action required, closes, cover sheets verified once for every crew. |
| 6:55 PM | Office | One rollup to Levi: done, still open, needs him. |
| 7:30 PM | Routes | End-of-day row moves after the office spreadsheet went out, then a blank map for the next day. |
| 8:00 PM | Billing | Nightly billing pass, then that day's questions to Levi. |
| 10:30 PM | Routes | Tracker health check. Levi hears about it only when something is left open. |

A separate worker ticks every 5 minutes, all day. The map worker applies the work-window and the dry/live switch.

## Architecture

```mermaid
flowchart TB
  Levi[Levi]
  Chief[Chief of Staff]
  Field[Field]
  Routes[Routes]
  Office[Office]
  Billing[Billing]
  Map[Route map and Pages worker]
  Cron[Cron worker every 5 min]
  Jobber[Jobber]
  GPS[Bouncie GPS]
  Tracker[Master Tracker on OneDrive]
  Mail[Company inbox]
  Handoff[Handoff files and locks]

  Levi --> Field
  Levi --> Routes
  Levi --> Office
  Levi --> Billing
  Levi --> Chief
  Chief -.->|writes rules| Field
  Chief -.->|writes rules| Routes
  Chief -.->|writes rules| Office
  Chief -.->|writes rules| Billing

  Map -->|Submit| Routes
  Jobber -->|completed visit| Map
  GPS -->|trip start and end| Map
  Cron -->|tick| Map
  Map -->|flagged jobs| Field
  Field -->|close the visit| Jobber
  Map -->|status and closes| Tracker
  Routes -->|route order| Tracker
  Routes -->|place visits| Jobber
  Office --> Mail
  Office --> Tracker
  Billing --> Tracker
  Billing -->|invoice drafts| Jobber
  Field --> Handoff
  Routes --> Handoff
  Office --> Handoff
  Billing --> Handoff
```

The worker still uses the route labels `boss` and `boss-fallback` for the old coordinator target. After the December change, completed visits and trip events go to Field when Field's URL and secret are set.

## What is in this folder

The samples are excerpts. Where a call would need a credential, the function is a stub or reads an environment variable. Placeholders you will see: `OWNER` (the owner's divider on the live sheet), `__SECTION__` and `__PLAN__` (filled per run), `ROUTE_MAP_HOST`, and names like `SUBMIT_TOKEN` and `PPI_TRACKER_LOCK`.

| File | What it shows | Copied from |
|---|---|---|
| `code/office-script-reorder-section.ts` | Cut-and-insert a day's rows into route order. Abort before any write if a row does not match. | `office-scripts/reorder-section.template.ts` |
| `code/office-script-sort-section.ts` | The same reorder as one sort, with a before/after check that no row was lost. | `office-scripts/sort-section.template.ts` |
| `code/tracker-one-writer.py` | File lock, re-find by job number and address, before-value check, and the map-worker lock body. | `scripts/tracker-api.py`, `scripts/day-sync-check.py` |
| `code/place-route-order.js` | Spread a crew's stops from 8:00 AM to 6:00 PM, and which visits must be left alone. | `worker/_worker.js` (`/api/place`) |
| `code/jobber-reorder-route.py` | Fallback rebuild: dry run, refuse field work, create, verify, then delete. | `scripts/jobber-api.py` (`reorder-route`) |
| `code/bouncie-status.py` | On-site distance from trip gaps, truck-to-crew match, and a device clock that runs behind. | `scripts/bouncie-api.py`, `scripts/live-pass.py` |
| `code/worker-relay.js` | Submit ping, Jobber HMAC, Bouncie shared key, dedupe, and forward-to-Field. | `worker/_worker.js` |
| `code/cron-tick.js` | The 5-minute worker. It only POSTs a tick. | `workers/ppi-route-cron/cron-worker.js` |
| `PROFILE_README.md` | GitHub profile text for [github.com/levirvigoren](https://github.com/levirvigoren). | Written for this showcase |

The private build also holds the full Pages worker, the map UI, the box-side Python tools, a read-only tracker dashboard, the bot playbook (rules, skills, and schedules), and offline tests that run on every push. Those files stay private. The full worker is thousands of lines and contains the live crew-to-truck map, so this folder has the relay and the placement math instead of the whole file.

## Publishing

Copy this folder into a new public repository. Leave the build repository private.

Suggested public name: **`ppi-bot-office`**

Suggested description: **Sanitized showcase of the Grok bot team that runs a Utah cable and fiber contractor's back office: tracker, routes, GPS, and billing.**

`PROFILE_README.md` is the README for the profile repository `levirvigoren/levirvigoren`. It links to `ppi-bot-office`. Change that link if you choose another name.
