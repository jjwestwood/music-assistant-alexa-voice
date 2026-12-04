# Music Assistant Alexa Voice Skill

Voice-control [Music Assistant](https://music-assistant.io) from Alexa. This skill searches your MA library/providers and starts playback on your existing MA players (Satellite, RackPi, Sonos, etc.).

## Home Assistant add-on (recommended)

This repository is a Home Assistant add-on repository. Install it directly in Supervisor:

1. **Settings → Add-ons → Add-on Store → ⋮ → Custom repositories**
2. Add: `https://github.com/Shaffer-Softworks/music-assistant-alexa-voice`
3. Install **Music Assistant Alexa Voice**
4. Configure `ma_token`, `default_player_id`, and verify `ma_url`
5. Start the add-on and open **Open Web UI** to verify players / MA connectivity

See [music_assistant_alexa_voice/DOCS.md](music_assistant_alexa_voice/DOCS.md) for full add-on setup and troubleshooting.

## Home Assistant Cloud (recommended for Alexa)

Use **Home Assistant Cloud (Nabu Casa)** for external access — no reverse proxy or port forwarding required.

1. Enable **Settings → Home Assistant Cloud → Remote Access**
2. Install the custom integration from `custom_components/music_assistant_alexa_voice` (HACS or manual copy)
3. Add the integration and set:
   - **Add-on URL:** `http://music_assistant_alexa_voice:5000`
   - **Cloud access token:** a long random secret
4. Use this Alexa skill endpoint:

```text
https://YOUR_ID.ui.nabu.casa/api/music_assistant_alexa_voice/alexa?token=YOUR_CLOUD_ACCESS_TOKEN
```

Full setup details: [music_assistant_alexa_voice/DOCS.md](music_assistant_alexa_voice/DOCS.md)

## Example utterances

- "Alexa, open music assistant"
- "Alexa, ask music assistant to play Fleetwood Mac"
- "Alexa, ask music assistant to play jazz in the kitchen"
- "Alexa, ask music assistant to pause"
- "Alexa, ask music assistant to skip"

## Architecture

```mermaid
flowchart LR
  Echo[Alexa Device] -->|HTTPS| Cloud[Home Assistant Cloud]
  Cloud --> HA[Home Assistant Integration Proxy]
  HA --> Skill[Add-on Flask Service]
  Skill -->|HTTP JSON-RPC| MA[Music Assistant API]
  MA --> Player[MA Player]
```

## Standalone Docker

You can also run outside Home Assistant:

```bash
cp .env.example .env
docker compose up -d --build
curl http://localhost:5055/health
```

Edit `.env`:

| Variable | Description |
|---|---|
| `MA_URL` | Music Assistant base URL, e.g. `http://192.168.1.10:8095` |
| `MA_TOKEN` | MA API bearer token |
| `DEFAULT_PLAYER_ID` | Player ID to use when no room is specified |
| `PLAYER_ALIASES` | Optional JSON map of friendly names → player IDs |
| `SKILL_ID` | Your skill's ID (`amzn1.ask.skill...`). Requests for other skills are rejected. Strongly recommended |
| `SKILL_VERIFY_REQUESTS` | Default `true`: check Alexa's signature, certificate chain and timestamp. Turn off only for local testing |
| `DEVICE_MAP` | Optional JSON map of Alexa deviceId → player ID, so "play X" plays on the Echo you spoke to. Unknown device IDs are logged |
| `DEBUG_PAGES` | Default `true`. Set `false` to hide `/` and `/players` (they list your players without authentication) |
| `ARTIST_RADIO` | Default `false`: an artist plays their own tracks. `true` plays a radio of similar artists |

### Request verification

`/alexa` only accepts requests that Amazon signed: the `SignatureCertChainUrl` must be under
`https://s3.amazonaws.com/echo.api/`, the certificate chain must be valid now, chain to a trusted root and be
issued for `echo-api.amazon.com`, the `Signature-256` must match the body, and the timestamp must be within
150 seconds. With `SKILL_ID` set, the request must also be for your skill. Anything else gets HTTP 400.
This matters when the endpoint is reachable from the internet: without it anyone could control your players.
The skill ID and timestamp are checked before any certificate is downloaded, and a certificate URL that failed is
not fetched again for a minute, so junk requests cannot keep the workers busy.

## Alternative: self-hosted HTTPS

If you are not using Home Assistant Cloud, expose the add-on or standalone Docker service with your own reverse proxy:

```text
https://alexa-voice.example.com/alexa
```

## Create the Alexa skill

1. Open the [Alexa Developer Console](https://developer.amazon.com/alexa/console/ask)
2. **Create Skill** → Custom → Provision your own
3. Import `music_assistant_alexa_voice/skill/interaction-model/en-US.json`
4. Invocation name: `music assistant`
5. Endpoint: your Home Assistant Cloud URL or self-hosted HTTPS URL

## Supported commands

| Voice command | MA API action |
|---|---|
| play {query} | `music/search` → `player_queues/play_media` |
| play music by / the artist {query} | artists only |
| play the album {query} | albums only |
| play the playlist {query} | playlists only |
| play the song {query} | tracks only |
| play {title} by {artist} | that artist's track or album, else the whole phrase |
| play something / anything / some music / surprise me | a random album from your library (Music Assistant's "Random albums" row) |
| play {query} in {room} | resolves player → play. The last "in"/"on" is tried first ("love in the dark in the kitchen"); if no split names a player, the whole phrase is searched. A room guessed this way must be whole words of a player name, and "room" alone never counts ("elephant in the room"). If the whole phrase is a title in your library or a well-known song ("dancing in the kitchen"), that plays on the default player instead; strangers' playlists and obscure albums of that name do not count |
| play in {room} | `player_queues/play` on that room's player (resumes its queue), after the reply. Silent when that player is the Echo you spoke to; otherwise "Playing on {room}". "Play music in {room}" is not this: it is a vague request in that room (a random album) |
| stop / pause in {room}, stop the {room}, stop the music in the {room} | `player_queues/stop` / `pause` on that room's player, after the reply; same silent-or-confirm rule ("Stopping Kitchen.") |
| pause | `player_queues/pause` |
| resume | `player_queues/play` |
| stop / cancel | `player_queues/stop`. Inside an open conversation (after "Ready..." or a question) they only end it and leave the music alone |
| next / skip | `player_queues/next` |
| previous / go back | `player_queues/previous` |

Every Music Assistant call that acts on a player runs after Alexa has had its answer (an Echo can take 6 s or
more to start or resume). Playback controls use their own small thread pool, so a stop never waits behind plays.
The skill stays silent when the target is the Echo you spoke to, because Music Assistant then sends that Echo its
own voice command; for another room's Echo, or a player that is not an Echo, it confirms aloud ("Playing Heat
Waves by Glass Animals on Kitchen.").

## Project layout

```text
repository.yaml
music_assistant_alexa_voice/     Home Assistant add-on
custom_components/
  music_assistant_alexa_voice/     HA Cloud proxy integration
hacs.json
docker-compose.yml                 Standalone Docker option
```

## Search ranking

An exact name match wins, and is taken as the broadest thing with that name: artist, then album, then track,
then playlist ("play glass animals" plays the artist, "play heat waves" the song rather than a stranger's
playlist of that name). Names that differ by a misheard letter ("kate"/"cate") count as a near match. Items in
your Music Assistant library get a bonus, so your own "Slipknot Kate" playlist beats someone else's exact
"Slipknot Cate"; the library is searched on the longest word of the request. Partial name matches keep Music
Assistant's order (track, album, playlist, artist). A result that shares nothing with the request is never played
unless the request names its artist ("play tame impala" may pick one of their tracks): when Music Assistant's
Spotify search times out, such leftovers are all that come back, so Alexa says "I couldn't find X just now. Try
again in a moment." instead. Say "play the playlist X" to search playlists only.

## Playing on an Echo

When the target player belongs to Music Assistant's `alexa` provider, the skill answers Alexa at once and
without speech, then starts playback in the background: Music Assistant then sends that Echo its own
"ask music assistant to play audio" command (via the
[Alexa skill prototype](https://github.com/alams154/music-assistant-alexa-skill-prototype)), which must not be
talked over. Give this skill a different invocation name from that one: the en-GB model in this fork is named
`jarvis`; change `invocationName` before importing it for your own skill. Pause, stop, resume, next and previous
are answered without speech on such players too, since Music Assistant relays them to the Echo by voice.

## Notes

- This skill controls MA players directly. It does **not** stream audio to the Echo speaker itself.
- For Echo-as-speaker streaming, see the official [Music Assistant Alexa player docs](https://www.music-assistant.io/player-support/alexa/).
