# loh-server

A Python private server for the (defunct) mobile game **Lord of Heroes**
(Unity / NHN Cloud Gamebase). It emulates the three backends the client used
to talk to — all now offline — so a patched APK can boot and play offline:

1. **Gamebase-emulation layer** — the minimal slice of NHN Cloud Gamebase the
   client calls at boot/login (`/ws` gateway + `/v1/api/conninfo` + `/launching/*`).
   We only support **guest login** (fake it; issue our own tokens). Nothing ever
   reaches NHN.
2. **Game protocol layer** — the game's own binary protobuf protocol over
   `POST /api` (348 protocol IDs; a working subset implemented).
3. **CDN layer** — `/cdn/*` static assets + rewritten manifest.

This is a faithful Python port of the Node/TypeScript **cannae** research
server. It reuses cannae's `cannae_protocol.proto` and its reverse-engineered
wire shapes; the porting notes and RVA references in the source comments come
from that project. Everything is self-contained — no dependency on any Clover /
NHN service.

## How the client reaches this server

The server is **transport-agnostic**: it just answers whatever host the device
connects on. Getting the client to connect here is the job of the separate
**cannae-mod** APK patcher (`../cannae-mod-main/apk_mod.py`, already in Python).
It redirects the launching URL + Gamebase WebSocket gateway to your host, flips
the client to plain HTTP, bypasses Gamebase field encryption, and injects a
Gamebase-init replay shim. Point its `server.launching_domain` at
`host:port` of this server (the same value as `advertised.host` below).

```
patched APK ──http/ws──▶  loh-server (this)  ──sqlite──▶ db/loh.db (users, progress)
   (cannae-mod)                │
                               └──reads──▶ table_en/tables.db (master), cdn/ (assets)
```

## Requirements

- Python 3.11+ (uses stdlib `tomllib`).
- A `.venv` with `aiohttp` + `protobuf` (already created here; see below).
- The master tables SQLite snapshot and the CDN dump (already present in the
  parent `LOH/` folder and wired up in `loh_config.toml`).

## Quick start

```powershell
# From loh-server/ — the venv already exists with deps installed.
.\run.ps1
#   or:  .venv\Scripts\python.exe -m loh_server
```

The server binds `0.0.0.0:<http_port>` and prints the port on startup.

To recreate the venv from scratch:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
# regenerate protobuf modules (only if proto/ changes):
.venv\Scripts\python.exe tools\fix_proto.py
.venv\Scripts\python.exe -m grpc_tools.protoc -Iproto --python_out=loh_server/pb ^
    cannae_share.proto cannae_gamedata.proto cannae_protocol.proto
```

> **Note on the proto files.** The extracted `.proto` set was made for
> protobuf.js, which is lenient about a C++ enum-scoping rule that `protoc`
> enforces. `tools/fix_proto.py` prefixes the 7 colliding enum *value* names
> (None, Unit, Effect, Skill, SkillComp, Attack, Dead) with their enum name.
> Enum value names never appear on the wire (only field numbers + enum
> integers), so this is a zero-impact transform. The fix is already applied to
> the committed `proto/`.

## Configuration

`loh_config.default.toml` is the tracked template; `loh_config.toml` is your
local override (untracked). Only keys that differ from the template need to
appear in the override. Any leftover `PLACEHOLDER` aborts startup.

| Key | Meaning |
|-----|---------|
| `paths.logs_dir` | Where request/trace logs go. |
| `paths.cdn_dir` | CDN root; `assets/` + `meta/` served under `/cdn/*`, manifest under `/v1/api/cdn/manifest`. |
| `paths.cdn_manifest_file` | Manifest filename inside `cdn_dir` (default `new_manifest.json`). |
| `paths.master_db` | Read-only master tables snapshot (`table_en/tables.db`). |
| `server.http_port` | Listener port (default 3000). |
| `advertised.host` | **The IP the device sees.** `127.0.0.1` is host-local only; use the PC's LAN IP for a real phone / Mumu / BlueStacks, or `10.0.2.2` for the stock Android emulator. Reflected into `serverConfig`, `serverAddress`, `gamebaseUrl`. |
| `dev.reuse_latest_guest_on_uuid_mismatch` | Dev convenience: adopt the most-recent guest row on an unrecognised UUID instead of creating a new one. |

The writable user DB lives at `db/loh.db` (WAL; auto-created).

## Endpoints

| Method | Path | Backed by | Purpose |
|--------|------|-----------|---------|
| GET | `/v1/api/conninfo` | `routes.conninfo` | Reflects host; points client at our manifest. |
| GET | `/v1/api/cdn/manifest` | `routes.cdn_manifest` | Serves manifest with external CDN hosts rewritten to us. |
| GET | `/cdn/*` | `routes.cdn_static` | Static asset file server (+ per-file headers from `meta/`). |
| GET | `/launching/*` | `routes.launching` | HTTP launching fallback. |
| POST | `/api` | `dispatch.route_request` | Game binary protobuf protocol. |
| WS | `/ws` | `routes.ws_gamebase` | Gamebase gateway: `getLaunching`, `getLaunchingStatus`, `idPLogin`, `tokenLogin`. |

(`/v1//v1/api/...` double-prefix aliases exist for the metadata-patched URL form.)

## Implemented scope

The boot → guest login → nickname → chapter-1 tutorial → **stage 1-1 clear**
path runs end-to-end (same milestone as cannae). Implemented `POST /api`
handlers (18):

`userLoginReq`, `userRegisterReq`, `checkUserNameReq`, `heartBeatReq`,
`lobbyFooterReq`, `worldMapFooterReq`, `getDungeonMileageReq`,
`getUserFamineRaidInfoReq`, `checkEnergyChargeTimeReq`,
`updateUserAutoSequenceReq`, `tutorialProgressReq`, `autoEquipGear`,
`upgradeGearReq`, `getUserCharacterCombatPowerByPresetIdxReq`,
`useCharacterExpItemReq`, `battleStartReq`, `battleEndReq`,
`getQuestClearRewardReq`.

Any unimplemented protocol falls back to a well-formed empty-`*Rsp` envelope
(carrying the correct protocolId), so the client's response-dispatch table
never NREs — extend by dropping a `@handler("xxxReq")` function into
`loh_server/handlers/`.

## Verified

- **Codec parity**: camelCase JSON round-trips identically to cannae's
  protobuf.js (field numbers are what matter on the wire).
- **Wire-shape parity vs the genuine server**: every field this server emits in
  `userLoginRsp` is a valid field present in the captured genuine response
  (`astridtraffic/misc/myinfomaybe/RESPONSE_Haiko_26.json`); the
  tutorial-critical `MsgUserCharacter` matches the genuine capture **exactly**
  (40/40 keys). Omitted fields are the unwired repeated lists (`userCostumes`,
  `userWeapons`, …), which the client treats as empty.
- **End-to-end**: conninfo/manifest host reflection, WS `getLaunching` +
  `idPLogin` (guest create) + `tokenLogin` (re-resolve), `POST /api`
  register→login→heartbeat, and `/cdn/*` static serving all pass locally.

## Project layout

```
loh_server/
  config.py         # tomllib loader (ports config.ts)
  constants.py      # protocol version + energy tunables
  pb_codec.py       # Request/MultipleResponse <-> camelCase dict (ports utils/proto.ts)
  session.py        # ticket rotation + token generation (ports core/session.ts)
  store.py          # writable user SQLite store (ports db/db.ts + db/schema/*.ts)
  master.py         # read-only master-table accessors (ports db/master.ts)
  gamelogic.py      # energy / combat_power / inventory / rewards / battle
  dispatch.py       # POST /api registry + router + response builder
  handlers/         # @handler("xxxReq") game-protocol handlers
  routes.py         # conninfo / launching / cdn / ws (Gamebase emulation)
  server.py         # aiohttp bootstrap (HTTP + WS on one port)
  pb/               # generated *_pb2 modules
  protocol_ids.json # protocolId <-> reqName/rspName catalog
proto/              # protoc-fixed cannae_*.proto
tools/fix_proto.py  # enum-collision fixer
```

## Extending: add a handler

1. Find the request field name the router logs (`[<sid>] <name>Req ...` or a
   `NO_HANDLER <name>Req` line).
2. Add a function in a `loh_server/handlers/*.py` module:
   ```python
   from ..dispatch import handler
   @handler("somethingReq")
   def handle_something(req: dict):
       return {"protocolId": <id>, "somethingRsp": { ... }}   # or a list of responses
   ```
3. Restart. `load_handlers()` auto-imports every module in `handlers/`.

Handlers work in camelCase dicts (matching the on-wire JSON). 64-bit ints
arrive as strings; enums as their symbolic names.
