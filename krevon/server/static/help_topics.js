/* What the "?" beside a setting says (help_panel.js). Short paragraphs;
   the full story lives in the guides on krevon.tv. */
window.krevonHelp && window.krevonHelp.register({
  'features': {
    title: 'Features',
    body: [
      'Each switch turns a whole part of Krevon on or off for the house.',
      'Switching a channel feature off hides its portal pages and its channel from every TV\'s Guide. The channel number stays reserved, so nothing else takes it, and switching it back on brings the channel back as it was.',
      'Settings for one station, show or TV stay on that station\'s, show\'s or TV\'s own page.',
    ],
    guide: {url: '/docs/optional-services/', label: 'Optional services'},
  },

  // ---- Channels
  'ppv': {
    title: 'Movies',
    body: [
      'Your movies on channel 3, on the TVs and in the app. Which movies are on it is chosen on the Movies page.',
      'With PPV off, the channel is a hub of rows as TV Shows is (Continue watching, Recently added, a row per genre) and every movie plays. With PPV on it is a rental channel.',
      'Off: channel 3 is hidden.',
    ],
  },
  'games': {
    title: 'Game Rentals',
    body: ['Console games to rent on channel 4: NES, SNES and Genesis. A rented game plays on its own channel (401 and up) for the rental\'s time.'],
    guide: {url: '/setup/games/', label: 'Games'},
  },
  'music': {
    title: 'Music',
    body: [
      'Krevon Music on channel 6, your library to browse and play on the TVs and the apps, and any music channels of your own.',
      'Podcasts are a place inside Music on every screen. Follow a show by its name (found in Apple\'s podcast directory), from the shows to try, or, in a browser or on the phone, by its feed\'s address. Each person has their own shows and their own place in every episode, so one started in the car goes on from there on a TV.',
      'The server looks for new episodes of the shows somebody follows every half hour, and it is the server that asks a show\'s hosts for its episodes and pictures and hands them on: those hosts see your server, never a phone or a TV. Nothing is asked while nobody follows a show.',
    ],
    guide: {url: '/setup/music/', label: 'Music'},
  },
  'theme_music': {
    title: 'Theme music',
    body: [
      'A show\'s theme plays quietly while its page is open on a TV: on a loop, fading in at the start and out at the end of each time through. It stops when an episode starts.',
      'A show has a theme when there is a file named theme.mp3 at the top of its own folder, next to its season folders (the name and place Plex uses). The library never takes that file in as an episode or a song.',
      'Off: no TV plays a theme. Each TV also has its own switch, "Theme music on TV Shows": in its Settings, and on the TVs page here.',
    ],
  },
  'weather': {
    title: 'Weather',
    body: [
      'Krevon Weather on channel 2, and a popup on every TV when there is a severe-weather alert for your place (US only).',
      'Off: the channel leaves the Guide and the server asks the weather services nothing. The location is set further down this page.',
    ],
    guide: {url: '/setup/weather/', label: 'Weather'},
  },
  'adult': {
    title: 'Adult channels',
    body: [
      'Channels that play from your adult folder. They are never in the Guide: a TV reaches one by its number, behind a 4-digit PIN. They are set up on the Adult page (Curation).',
      'Off: the PIN is refused, so the channels can\'t be watched, nobody can open an adult title, and the Adult page is gone from the menu. Nothing is deleted; switch it back on and they work as before.',
    ],
  },
  'incoming_switch': {
    title: 'Uploads',
    body: [
      'Copy new episodes into the uploads folder and the server works out which episode each is and files it into the library (Library › Incoming shows what is waiting).',
      'Off: the folder is left alone. On the Mac and Windows server apps, choose the uploads folder on the Incoming page first.',
    ],
  },
  'tvshows': {
    title: 'TV Shows',
    body: ['Your library on demand on channel 5: browse, resume where you left off, and play on with Up Next. Continue Watching and the show pages stay in the portal either way.'],
  },
  'studio': {
    title: 'Studio',
    body: ['Run your stations from the couch on channel 99: browse stations and their rules, pause or resume shows, restart a series, rebuild a schedule. A 4-digit Studio PIN, set on the TV the first time, keeps it locked.'],
  },

  // ---- Watching
  'livetv': {
    title: 'Live TV in a browser',
    body: [
      'Watch any channel in a web browser (the portal\'s Watch Live TV). The server re-encodes each channel being watched, so it uses the server\'s processor or graphics card while someone watches.',
      'The TVs don\'t need this: they play the files directly. Picture size and quality are on Stream Settings.',
    ],
    guide: {url: '/setup/gpu/', label: 'A graphics card'},
  },
  'ppv_stream': {
    title: 'Movies in a browser',
    body: ['Play movies in a web browser. Like Live TV in a browser, the server re-encodes the movie while it plays. Quality is on Stream Settings.'],
  },
  'loudness': {
    title: 'Loudness leveling',
    body: [
      'Keeps the volume even across the house, the way broadcast TV does: a loud commercial is brought down to the show\'s level within a fraction of a second, and nothing clips.',
      'It changes nothing in your files; it works as things play. The target level is on Stream Settings (−24 LUFS, the US broadcast standard, unless you change it).',
    ],
  },

  // ---- Commercials
  'commercial_era_match': {
    title: 'Era-matched commercials',
    body: [
      'Breaks pull commercials from the show\'s decade: a 1985 show gets 1980s ads. A show\'s decade comes from its release year; a commercial\'s from the Commercial Vault.',
      'When there aren\'t enough from that decade it uses nearby decades, then any ad, so a break is never silent. A station can choose differently on its own page. Applies to schedules made from now on.',
    ],
  },
  'youtube_import': {
    title: 'YouTube import',
    body: [
      'Import commercials from YouTube videos and playlists in the Commercial Vault. It takes YouTube links only.',
      'It needs two tools that don\'t come with Krevon, yt-dlp and Deno, downloaded from their own releases on GitHub when you set it up. They update in the Vault without waiting for a new Krevon.',
      'Off: the Vault doesn\'t offer it, and the server sets up and checks nothing for it.',
    ],
  },

  // ---- Apps and network
  'address_switching': {
    title: 'Following the server',
    body: [
      'Your TVs and phones reach this server at the right address by themselves: its home address at home, your Tailscale network when they are away (Away from home, above), or an address of your own if you set one up. Each address is checked to be this server before a device uses it.',
      'Which addresses they are told is under Where this server answers. Off: no addresses are given out, and each device stays at the address it was set up with (from its next start).',
    ],
    guide: {url: '/setup/away/', label: 'Away from home'},
  },
  'direct_address': {
    title: 'Direct address',
    body: [
      'An address of your own, like tv.example.com, where the people of your house can sign in and watch in any browser, from anywhere, with nothing installed. It is for someone who has a domain name and is willing to set one thing on their router. Your TVs and phones don\u2019t need it: they use Away from home.',
      'To set it up: point a name of your own at your home\u2019s address (a record at whoever looks after your domain; at Cloudflare it must be "DNS only"). On your router, send the internet\u2019s port 443 to this server, at the port shown on the card (and port 80 to the same place, if you like: a browser given the bare name asks plainly first, and is sent on to https). Type the name on the card, save, and switch it on. The server gets its own certificate from Let\u2019s Encrypt within a minute or two and renews it by itself; switching this on is agreeing to Let\u2019s Encrypt\u2019s terms for a certificate.',
      'At this address everyone is someone who watches, whoever they sign in as: the watching side of the portal and what plays. Nothing that looks after the server answers there; do that at home, or through Portal from anywhere.',
      'If the card says it is waiting, it says why: the name doesn\u2019t point at your home yet, or port 443 doesn\u2019t reach this server. It tries again by itself every quarter of an hour.',
    ],
  },
  'known_callers': {
    title: 'Known devices only',
    body: [
      'The server answers only people who are signed in and the TVs and phones you paired. Signing in, pairing a TV, using an invite and the apps\u2019 own updates still answer anyone, as they must. Everything else (what plays, the guide, the library, settings) is refused to a caller that says nothing about who it is.',
      'It is always on: that is how a server runs, and there is no switch for it. "What it has refused" lists who asked without saying who they are in the last week, with the name of the TV or phone when it is one you paired. An up-to-date TV or app says who it is on every request; one that is listed needs its update, and the apps\u2019 updates are always answered.',
      'A script or another program of yours that asks the server for things uses a key of its own: make one under Access keys, on the Users page.',
      'A person signed in as a watcher is also held to watching: a watcher\u2019s request to change anything about the server is refused, whatever a page shows.',
    ],
  },
  'server_addresses': {
    title: 'Where this server answers',
    body: [
      'At home: the address the server finds by itself. "Use another address" is for the rare case it finds the wrong one.',
      'Away from home: with Away from home on, the TVs and phones you pair join your Tailscale network and reach the server there, with no address to set. A device that runs the Tailscale app itself is told the server\'s address on that network.',
      'An address of your own: only if you run a tunnel or opened a port on your router yourself. Names the server was once reached at are listed too: turn one off to keep it from the apps, or remove it when it is gone for good (it comes back by itself if the server is ever reached at it again).',
    ],
    guide: {url: '/setup/away/', label: 'Away from home'},
  },
  'tuner': {
    title: 'Plex and Jellyfin',
    body: [
      'Krevon answers as a network TV tuner, so Plex and Jellyfin can show your channels in their Live TV, with the Guide.',
      'The addresses to give them, and a new key, are on the Plex & Jellyfin page.',
    ],
    guide: {url: '/docs/plex-jellyfin/', label: 'Plex and Jellyfin'},
  },
  'bonjour': {
    title: 'Found on the home network',
    body: [
      'The server announces itself on the home network (Bonjour), so TVs and apps find it without typing an address.',
      'Off: type the server\'s address on each TV and app. Takes effect when the server next starts.',
    ],
  },

  // ---- Schedules
  'auto_extend': {
    title: 'Schedules extend themselves',
    body: ['Every station\'s schedule is kept a few days ahead without you making it. How far ahead, and when, is on the Auto-extend page.'],
  },
  'legacy_grid': {
    title: 'Legacy grid editor',
    body: ['The original drag-and-drop schedule grid. Every station schedules through Lineup rules now; off removes the Grid tab from the schedule pages for everyone. Changes nothing on air.'],
  },
  'fallback_tag': {
    title: 'Fallback content',
    body: [
      'What fills a gap nobody planned: an empty part of the day, a series with nothing left to play, or a tag with nothing that fits. Gaps you made on purpose (off-air, sign-off) stay as they are.',
      'A tag that mixes short clips (under 30 minutes) and longer fill (30 to 60) fits any gap: bumps, classic shorts, music videos. A station can choose its own on its page.',
    ],
  },

  // ---- Credits
  'ppv_credits': {
    title: 'PPV',
    body: [
      'Pay-per-view: makes the Movies channel a rental channel, the way cable had one: a slideshow of the movies, and a movie costs credits from a weekly allowance. A movie rented this week plays again free.',
      'Off: nobody rents anything. The channel is the Movies hub and every movie plays.',
    ],
  },
  'game_credits': {
    title: 'Game credits',
    body: ['Game rentals cost credits from their own weekly allowance, separate from PPV\'s. Off: rentals are free.'],
  },
  'credit_allowances': {
    title: 'Weekly allowances',
    body: [
      'How many rentals each viewer gets a week. Every viewer resets to these amounts on Monday at midnight; a change applies from the next reset.',
      'Bonus credits given on the PPV and Games pages add to the current week only.',
    ],
  },

  // ---- Integrations
  'subtitles': {
    title: 'Subtitle downloads',
    body: [
      'Fetches subtitles from OpenSubtitles for videos that have none. Needs a free OpenSubtitles account, entered on API Keys.',
      'Off: nothing is sent to OpenSubtitles. Subtitles already in your files are used either way.',
    ],
    guide: {url: '/setup/subtitles/', label: 'Subtitles'},
  },
  'away_net': {
    title: 'Away from home',
    body: [
      'Lets your TVs and phones reach this server from anywhere: a hotel, a holiday home, a phone in the car. It uses Tailscale, a private network between your own devices. An account is free for a household, and it is yours, not Krevon\'s.',
      'Setting it up is one step, and the only time you go to Tailscale. Make an account if you have none. Open Tailscale\'s Keys page (the card has the button), press Generate access token (one day is long enough), copy it and paste it into the card.',
      'With that the server joins your network, and from then on looks after itself and every TV and phone you pair: each joins by itself when you say yes on it, under "krevon-" and its name, and follows its name when you change it. Nothing runs out and nothing has to be approved.',
      'The token is used once and forgotten. With it the server adds a tag for its devices to your Tailscale access rules (one line; the rest is left as it was) and makes a credential of its own, kept with the server\'s other secrets. That credential can add, rename and remove Krevon\'s devices on your network, and nothing else.',
      'Nothing is opened on your router. A request that comes over your network is treated as one from outside your home: it needs a paired TV or a sign-in.',
      'Invite a device that isn\'t at home: a TV or phone that has never been on your home network can\'t find this server. Make an invite (who it is for; for a phone, whose it is), send the code or show its picture, and the person pastes or scans it in the Krevon app. It lets one device in, once, and is good for a day.',
      'Portal from anywhere (off unless you turn it on): gives this portal an address on the public internet, so you can open it in any browser with nothing installed. It is for managing the server only: nothing plays through it, and TVs and phones never use it. You still sign in.',
      'The name is this server\'s name on your network; letters, numbers and hyphens. In a browser that is on your Tailscale network, the https address works when your Tailscale account has HTTPS certificates turned on.',
      'Off: the server leaves the network and comes back by itself when you turn it on. Disconnect also signs it out. "Stop letting devices join by themselves" forgets the server\'s credential; to remove it for good: Tailscale, Settings, Trust credentials.',
    ],
  },
  'artist_bios': {
    title: 'Artist bios',
    body: [
      'An artist with no description gets a short one: the opening paragraph of the artist\'s Wikipedia page, ending "From Wikipedia." It shows on the artist\'s page on every screen.',
      'The page is found through MusicBrainz, which already looks up your album covers: the artist there names its Wikipedia page. An artist found by name alone has to be MusicBrainz\'s sure match with the same name, because a wrong bio is worse than none; an artist you pinned to a MusicBrainz ID is taken at your word.',
      'A few artists are looked up after each library scan, the ones with the most songs first, so a big library fills in over some days. What is sent: the artist\'s name to MusicBrainz, then the ID of its entry to Wikidata and the title of its page to Wikipedia. No key or account is needed.',
      'What you write yourself is never replaced. To change a bio: Library, Music, the artist, Edit, and type your own words. A bio you only delete is written again at a later scan.',
      'Off: nothing more is looked up. Bios already written stay until you change them.',
    ],
  },
  'lyrics_lookup': {
    title: 'Lyrics lookup',
    body: [
      'Looks up the lyrics of songs that have none, or only lines without times, on LRCLIB (lrclib.net: free, no account), and saves them as .lrc files beside the songs in your music folder. Every screen shows them, and another Krevon server reading the same folder has them too.',
      'For each song it sends LRCLIB the title, artist, album and length. A match must be the same length within two seconds. It asks slowly, one song every two seconds, and the song now playing first.',
      'Timed lyrics you already have are never touched, and a song\'s tags are never changed. A .lrc of yours without times is replaced when timed lyrics are found; yours goes to the folder\'s .Trash for 30 days.',
      'If the lyrics found are another song\'s: Library, Music, the artist, the album, the pencil on the song, Wrong lyrics. They are not looked up again.',
      'Off: nothing is sent to LRCLIB. Lyrics already beside your songs are shown either way.',
    ],
  },
  'localai': {
    title: 'Transcripts and a local LLM',
    body: [
      'Optional, and everything runs on your own computers. Whisper turns the speech in your library into transcripts; a language model you run with Ollama then reads them to judge commercial breaks, translate subtitles and name commercials.',
      'Intro, recap and credits detection and commercial breaks work without these. A switch takes effect within about 30 seconds.',
    ],
    guide: {url: '/setup/llm/', label: 'Transcripts and a local LLM'},
  },
  'whisper': {
    title: 'Whisper transcription',
    body: [
      'Transcribes the episodes, movies and commercials in the library, on an NVIDIA graphics card when there is one, else on the processor (slower: it works through the library over days).',
      'The speech model (about 1.6 GB) is downloaded the first time.',
    ],
    guide: {url: '/setup/llm/', label: 'Transcripts and a local LLM'},
  },
  'ollama': {
    title: 'Language model (Ollama)',
    body: [
      'A model you run with Ollama reads the transcripts: it judges each candidate commercial break, translates subtitles for episodes not in English, and names commercials.',
      'Install Ollama on this computer or another one, pull the model, and enter its address. Without it these jobs wait; nothing else changes.',
    ],
    guide: {url: '/setup/llm/', label: 'Transcripts and a local LLM'},
  },

  // ---- Background work
  'background': {
    title: 'Background work',
    body: [
      'Work this server does besides playing to the TVs. The TVs play the files directly, so none of this affects them.',
      'On a small server (a NAS, or a machine with few cores, little memory or no video encoder) some of it starts off or limited when the server is first set up; the card says so. Switch a card on to run that work the standard way.',
    ],
  },
  'bg-livetv': {
    title: 'Live TV in a browser: standard size',
    body: ['On: up to 2 channels at a time at 1280×720. Off: 1 at a time at 960×540, which a small server keeps up with. Fine-tune on Stream Settings.'],
  },
  'bg-subtitle_ocr': {
    title: 'Subtitle text from pictures',
    body: ['Reads picture-based subtitle tracks (Blu-ray subtitles) into text subtitle files beside the video, for files that have no text subtitles. Heavy on the processor while it runs.'],
  },
  'bg-media_segments': {
    title: 'Intro and credits detection',
    body: ['Finds where intros, recaps and credits start in each episode, for skipping and for the end of a show. On: whenever new episodes arrive. Off: overnight only (01:00 to 07:00, server time).'],
  },
  'bg-content_verify': {
    title: 'Episode check',
    body: ['Checks from its transcript that each episode file is the episode its name says, and puts right the titles and numbers it is sure of. Needs transcripts. On: whenever there is something to check. Off: overnight only (01:00 to 07:00).'],
  },
  'bg-chapter_detection': {
    title: 'Chapter detection',
    body: ['Finds the commercial-break points in new files after each library scan. On: right after the scan. Off: overnight only (01:00 to 07:00), for everything the day\'s scans added.'],
  },

  // ---- The rest of the page
  'weather_location': {
    title: 'Weather',
    body: [
      'Channel 2, Krevon Weather. The location drives every slide: current conditions, the 5-day forecast, nearby cities, the almanac and the radar map.',
      'Set it to the town you live in. The data comes from Open-Meteo, the radar from RainViewer.',
    ],
    guide: {url: '/setup/weather/', label: 'Weather'},
  },
  'partial_hash': {
    title: 'Content fingerprints',
    body: [
      'A small fingerprint of each file (its first and last 64 KB, and its size), used to tell two files apart when a rename leaves them looking alike (same size, same time).',
      'Worth turning on if your file names change often. Costs a few milliseconds per new file; existing files are fingerprinted as the scanner meets them again.',
    ],
  },
  'player_updates': {
    title: 'Player updates',
    body: [
      'Mac and Windows TVs update from this server only, never from the internet: to the player versions that came with this server\'s version of Krevon, or a newer player fix Krevon has made for it.',
      'The server downloads those from Krevon\'s release site and checks every file against Krevon\'s signature before offering it. The server itself never updates this way. Linux TVs follow this server\'s version by themselves. Only paired TVs (and admins) can download them.',
    ],
  },
});

/* Library, Convert, Incoming, Programming (2026-12-09). */
window.krevonHelp && window.krevonHelp.register({
  'convert': {
    title: 'When to convert',
    body: [
      'Convert a file that stutters while it plays, usually an old DivX or Xvid AVI: re-encoding it to MKV or MP4 with today\'s video fixes that.',
      'MKV keeps several subtitle and sound tracks; MP4 plays nearly everywhere.',
      '<strong>An MP4 slow to start away from home:</strong> an MP4 keeps its index in one block (up to about 20 MB for an hour) that a player downloads whole before the first frame; on a phone that can take half a minute. An MKV\'s index is a few kilobytes. Choose MKV and leave video on <strong>Automatic</strong>: the same picture, sound and subtitles in the new container, nothing re-encoded.',
      '<strong>Automatic</strong> re-encodes only video that is not H.264 or H.265 already (an old AVI), with this server\'s encoder. <strong>Copy</strong> never re-encodes. The <strong>Re-encode</strong> choices always do, even a file that is fine as it is: it comes out larger or worse, so pick one only to change the kind of video on purpose.',
      'Subtitles stay tracks of their own, turned on and off while watching, whichever you choose.',
    ],
  },
  'convert_replace': {
    title: 'Replace original after conversion',
    body: [
      'On: each finished conversion takes the original\'s place. The library entry, its details and its chapter and break points stay, and schedules follow. The original is kept for 30 days in a dated folder, then cleared away by itself. A file on the air right now waits until it is off the air.',
      'Off: the conversion is written beside the original (<code>name.converted.mkv</code>) and nothing else changes.',
    ],
  },
  'subtitle_webcode': {
    title: 'Subtitles written as web code',
    body: [
      'Subtitles made from TV captions sometimes store characters as web code: <code>&amp;gt;&amp;gt; HELLO.</code> where the screen should say <code>&gt;&gt; HELLO.</code>',
      '<strong>Check</strong> looks through the library\'s subtitles (the first 20 minutes of each file\'s own tracks, and the <code>.srt</code> files beside them) and lists what it would change, changing nothing.',
      '<strong>Clean</strong> fixes the files you pick: a file\'s own tracks through a conversion job (picture and sound copied as they are), a <code>.srt</code> at once. Every original goes to <code>.Trash</code>.',
    ],
  },
  'reconcile': {
    title: 'Renamed files',
    body: [
      'Files that disappeared in the last scan, each paired with new files that look like it (same size and time).',
      'Pick the right one and <strong>Link</strong>: the library entry moves to the new name, its schedule follows, and the series keeps its place. <strong>Skip</strong> when the missing file really was deleted.',
    ],
  },
  'chapters': {
    title: 'Chapter markers',
    body: [
      'Commercial breaks go where chapters are. A file\'s own chapters are used when it has them; otherwise the server finds break points from fades to black, silences and scene changes.',
      'It runs by itself: each library scan takes the files it added and a few older ones still without chapters, at low priority, so anything missed is caught up over the next scans. A server set to detect overnight waits for the night.',
      'It is heavy: roughly 2 to 15 minutes a file. The buttons do the whole backlog now, or again after changing the thresholds; limit them to TV Shows to stay quick.',
    ],
  },
  'incoming': {
    title: 'Uploading',
    body: [
      'Put each show in its own folder (<code>incoming/Psych/…</code>); season folders are optional. Files still copying are left alone.',
      '<strong>Ready to file</strong> means the title, number and soundtrack agree and the episode is missing from the library. Anything that would replace or duplicate a library file, or doesn\'t add up, waits here for you.',
      'Filing moves the file into the show\'s folder with TMDB\'s numbering and adds it to the show\'s sequences. <strong>Discard</strong> moves an upload to <code>.Trash</code>. Either can be undone for a week.',
    ],
  },
  'one_time_change': {
    title: 'One-time change',
    body: [
      'Airs once on that date instead of the regular schedule, even in sign-off hours. A show already scheduled across that time keeps its slot: you\'re told before saving, and the list shows whether each change airs.',
      'The window is made again at once, and afterwards everything goes back to normal. Programming that repeats (weekly, seasonal, yearly) belongs on the <strong>Lineup</strong> tab as a rule.',
    ],
  },
  'library_health': {
    title: 'Library Health',
    body: [
      'Every night the server checks the TV library against the disk, TMDB and the schedule: files the library lost track of, numbering that disagrees, sequences out of order, upcoming blocks that would play a missing file, the same episode under two names, subtitles from another episode, and files that stop before their end.',
      'The checks change nothing: they are the list of what to look at.',
      '<strong>Leftovers</strong>, at the bottom, are records the server still keeps about things that are gone: a show\'s older record from before TMDB knew it, play counts and checks of files that were deleted, what was looked up about a show that left. Open one to see what would go; <strong>Clear</strong> removes those records and nothing else. No file is touched. A file only counts as gone when it is not in the library, not on disk, and its drive is connected.',
    ],
  },
  'pool_calendar': {
    title: 'Calendar',
    body: [
      'Rules tied to dates that add commercial pools or themed bumps to every station that airs commercials: holidays, seasons, one-off events, without editing each station.',
      'They add to a station\'s own pools; a bump rule can <strong>replace</strong> the bumps for its dates instead.',
      '<strong>Holiday commercials</strong> play only between their holiday\'s dates; which ads a holiday has is on <a href="/static/commercials.html#cv-holidays">Commercials › Holiday commercials</a>. The count beside a holiday is its number of ads.',
      'A new or changed rule applies to schedules made from then on: use <a href="/static/schedule.html">Schedule</a> (Add Time) for the days already made.',
    ],
  },
});

/* The station editor (2026-12-09). */
window.krevonHelp && window.krevonHelp.register({
  'station_commercials': {
    title: 'Commercials',
    body: [
      '<strong>Classic breaks:</strong> commercial breaks, shows on the half hour (the default).',
      '<strong>No commercials, on the grid:</strong> shows still start on :00 and :30 and each episode plays straight through; the rest of the slot is a few bumps, the Station ID, then the Coming Up card.',
      '<strong>No commercials, back to back:</strong> episodes play one after another off the grid with only the Coming Up card between them. Time no episode fits gets bumps, the Station ID and the Coming Up card, and a scheduled show can start at its time or around it.',
      'Applies from the next time the schedule is made.',
    ],
  },
  'station_break_mode': {
    title: 'Break quality',
    body: [
      '<strong>Scheduled:</strong> every break is filled.',
      '<strong>Natural:</strong> a mid-show break goes only where a seam is proven (the intro\'s fingerprint, the language model\'s break judge, or a sure scene cut); otherwise the show plays through and the commercials air after it.',
      '<strong>Commercials at the end:</strong> every show plays straight through and all its commercials air at the end of its block. One show can also be set this way on its own page, on any station.',
      'Applies from the next time the schedule is made.',
    ],
  },
  'station_playlist': {
    title: 'Playlist channels',
    body: [
      'A playlist channel shuffles every video in the chosen folder (and its subfolders) on a real schedule: tune away and back and you\'re where the channel is now, not back at the start.',
      'The least-played videos come first, so everything cycles through evenly. Videos play back to back, with no commercials and no gaps; bumps are optional, as often as you choose.',
    ],
  },
});

/* API Keys (2026-12-09). Every key is kept in the server's secrets file,
   readable by the server only, and never shown whole. */
window.krevonHelp && window.krevonHelp.register({
  'key_tmdb': {
    title: 'TMDB',
    body: [
      'TMDB (themoviedb.org) gives movies, shows and episodes their posters, titles and descriptions: in library scans, the details editor, PPV, everywhere Krevon looks something up.',
      'The key is kept in the server\'s secrets file, readable by the server only. Only its last few characters are ever shown.',
    ],
    guide: {url: '/setup/tmdb/', label: 'Posters, episode titles and descriptions'},
  },
  'key_imvdb': {
    title: 'IMVDb',
    body: [
      'The music-video database: the director, year, artist and song title on the on-screen music-video strap, together with MusicBrainz (label and release year). Used by stations with the music video info strap on.',
      'Kept in the server\'s secrets file; never shown whole.',
    ],
    guide: {url: '/setup/music/', label: 'Music'},
  },
  'key_tvdb': {
    title: 'TheTVDB',
    body: [
      'A third opinion for matching episodes by title: when a file\'s episode title isn\'t in TMDB or TVmaze (most rips are named from TheTVDB), TheTVDB finds the right season and episode, and TMDB\'s details follow.',
      'Used by Match episodes by title and the episode-title check on Manage Shows. Kept in the server\'s secrets file; never shown whole.',
    ],
  },
  'key_discogs': {
    title: 'Discogs',
    body: [
      'The main source of the album and record label on the music-video strap: it knows far more commercial releases than MusicBrainz, which stays on as the fallback. Used by stations with the music video info strap on.',
      'Kept in the server\'s secrets file; never shown whole.',
    ],
    guide: {url: '/setup/music/', label: 'Music'},
  },
  'key_igdb': {
    title: 'IGDB',
    body: [
      'IGDB (run by Twitch) gives the games library its cover art, titles, descriptions and years. The Client ID and Client Secret both come from a Twitch developer application.',
      'Kept in the server\'s secrets file. Saving a new one takes effect at once.',
    ],
    guide: {url: '/setup/games/', label: 'Games'},
  },
  'key_opensubtitles': {
    title: 'OpenSubtitles',
    body: [
      'Subtitles for movies and episodes that have none. Sign in with your own OpenSubtitles account: a free one works, and its tier sets how many a day it can download.',
      'A subtitle is saved beside its video under the same name, so it always lines up. Fetching is switched on and off under Features.',
    ],
    guide: {url: '/setup/subtitles/', label: 'Subtitles'},
  },
});

/* Stream Settings and Plex & Jellyfin (2026-12-09). */
window.krevonHelp && window.krevonHelp.register({
  'tuner_page': {
    title: 'Plex and Jellyfin',
    body: [
      'Krevon can be a TV tuner for Plex (Live TV &amp; DVR, which needs Plex Pass), Jellyfin, Emby and Channels DVR. They get your channels as a Krevon TV plays them, with the commercials, bumps and Coming Up cards, and the schedule for their own guide.',
      'They don\'t get Krevon\'s Guide, PPV, Games or Studio: those need a Krevon TV.',
    ],
    guide: {url: '/docs/plex-jellyfin/', label: 'Plex and Jellyfin'},
  },
  'tuner_addresses': {
    title: 'The addresses',
    body: [
      'Paste these into Plex or Jellyfin, using the way that app reaches this server: the address you opened this page with, or the server\'s home or Tailscale address.',
      'Anyone with these addresses can watch your channels. Plex and Jellyfin on your home network can also find Krevon by themselves (Jellyfin: Detect My Devices).',
    ],
    guide: {url: '/docs/plex-jellyfin/', label: 'Plex and Jellyfin'},
  },
  'livetv_streams': {
    title: 'Live TV streams',
    body: [
      'How the server makes a channel for a browser: started when someone tunes in, stopped a while after the last viewer leaves.',
      'A change applies to streams started afterwards; one already playing keeps its size and quality until it stops.',
    ],
  },
  'multi_aspect': {
    title: 'Multi-aspect streams',
    body: [
      'Two encoders side by side, one 16:9 and one 4:3, so a channel that mixes a widescreen show with 4:3 commercials never shows bars inside bars.',
      'It costs about twice the processor per channel being watched. A station can choose differently on its own page.',
    ],
  },
  'loudness_target': {
    title: 'Loudness target',
    body: [
      'The level the whole house\'s loudness leveling aims for, in LUFS (browsers and TVs). −24 is the US broadcast standard, the level cable channels aim for.',
      'Lower (more negative) is quieter overall, higher is louder; −31 to −16. Loudness leveling is switched on and off under Features.',
    ],
  },
  'ppv_streams': {
    title: 'Movie streams',
    body: [
      'How the server makes a rented movie for a browser (Stream in browser on the PPV page).',
      'A change applies to movies started afterwards; one already playing keeps its settings until it stops.',
    ],
  },
});

window.krevonHelp && window.krevonHelp.register({
  'prune_held': {
    title: 'Files that look deleted',
    body: [
      'A scan removes a deleted file\'s entry from the library. When a large share of a category goes at once, it keeps them instead: that is what an unplugged drive or a network share that dropped looks like, and removing them would lose their play history and their places in series and schedules.',
      'If you really deleted them (rebuilding your music, say), press <strong>They were deleted: remove them</strong>. If a drive is unplugged, plug it back in and run Update Library: nothing is lost.',
    ],
  },
});

/* The rest of the portal (2026-12-09): each page's longer explanations. */
window.krevonHelp && window.krevonHelp.register({
  "adult_root": {
    "title": "Adult folder",
    "body": [
      "The folder your adult content lives in. Its subfolders can each be a channel's folder, or a channel can play the whole folder."
    ]
  },
  "key_tmdb_get": {
    "title": "Getting a TMDB key",
    "body": [
      "Sign up at <a href=\"https://www.themoviedb.org/settings/api\" target=\"_blank\" rel=\"noopener\">themoviedb.org/settings/api</a> and copy the <strong>API Key</strong> (the short one), not the much longer API Read Access Token.",
      "The key is yours, and so is the agreement with TMDB: their free API is for non-commercial use."
    ]
  },
  "key_discogs_get": {
    "title": "Getting a Discogs token",
    "body": [
      "Sign in at <a href=\"https://www.discogs.com/settings/developers\" target=\"_blank\" rel=\"noopener\">discogs.com/settings/developers</a>, click <strong>Generate new token</strong>, and paste the personal access token here. Free; 60 requests a minute."
    ]
  },
  "key_igdb_get": {
    "title": "Getting IGDB credentials",
    "body": [
      "Sign in at <a href=\"https://dev.twitch.tv/console/apps\" target=\"_blank\" rel=\"noopener\">dev.twitch.tv/console/apps</a> and register an application (any OAuth redirect address works, e.g. http://localhost; category Application Integration).",
      "Then copy its Client ID and a generated Client Secret here."
    ]
  },
  "backups": {
    "title": "Backups",
    "body": [
      "Each backup is a copy of the server's database: the library, schedules, sequences, history. Make one before anything risky and restore it to go back.",
      "The server makes one every night by itself and keeps a rolling set; a pinned backup is kept beyond that."
    ]
  },
  "clients": {
    "title": "TVs",
    "body": [
      "Every TV that has been in touch with this server lately, found by itself: nothing to set up.",
      "You can send any of them a command (Sync, Restart and others) from here, also when it isn't on your home network.",
      "This TV's settings, on a TV's card, change that TV's own settings (weather popups, starting channel, subtitles and so on); it applies them within seconds."
    ]
  },
  "client-list": {
    "title": "Always-listed TVs",
    "body": [
      "TVs that sync from this server show up by themselves. List one here to always show it, even while it's off (so you can see it's down), to show one that hasn't synced yet, or to give it a name, a type and a note."
    ]
  },
  "vault": {
    "title": "Commercial Vault",
    "body": [
      "The commercials your stations air, each with its decade, so a break can match the show's era.",
      "Bring in new ones, see which decades are thin, and split long recordings into single ads (you review them before they go on the air)."
    ]
  },
  "holiday_ads": {
    "title": "Holiday commercials",
    "body": [
      "A holiday ad plays only during its holiday's dates, never the rest of the year.",
      "Tag ads here with <strong>Find likely ones</strong>, or on any ad below with its Occasion menu. A change of dates reaches the TVs as each station's schedule is made again."
    ]
  },
  "archive_search": {
    "title": "Search archive.org",
    "body": [
      "Finds collections of commercials on archive.org: items with several files, and long recordings (single short ads are left out). Strongest for classic and pre-1970s eras.",
      "Queue one and it is staged for review like any other source."
    ]
  },
  "needs_look": {
    "title": "Needs a look",
    "body": [
      "Commercials that look cut wrong: several ads in one clip, a scrap of the next ad, fragments.",
      "<strong>Split it</strong> stages the clip in Review (scraps under 10 seconds are left out; the original retires once you land the pieces). <strong>Cull</strong> takes it out of rotation. <strong>Keep as is</strong> is remembered, and it won't be listed again."
    ]
  },
  "review_land": {
    "title": "Review",
    "body": [
      "Clips that look like real ads (12 to 65 seconds) are picked for you; fragments and over-long clips are flagged and left off.",
      "Glance, adjust, then <strong>Land selected</strong> (the rest stay here for another look) or <strong>Land + discard rest</strong> to finish in one go. Nothing here is on the air yet."
    ]
  },
  "library_scan": {
    "title": "Updating the library",
    "body": [
      "The server rescans every library folder now and then by itself: it picks up new files and lets go of deleted ones. You don't normally need this.",
      "Use the buttons when you've just added something and don't want to wait. Switch categories on to scan only those; leave them all off to scan everything."
    ]
  },
  "library_rebuild": {
    "title": "Update or Rebuild",
    "body": [
      "<strong>Update</strong> picks up new and changed files only, quickly. Use it almost always.",
      "<strong>Rebuild</strong> reads every file again, with its details, artwork and tags. Use it after changing a show's details files, or when something looks wrong."
    ]
  },
  "chapters_buttons": {
    "title": "Detect Chapters",
    "body": [
      "<strong>Detect Chapters</strong> looks at files that have no chapters yet. Files with their own chapters, or chapters you set, are never touched.",
      "<strong>Re-detect Derived</strong> runs again on the ones it found itself, after changing the thresholds."
    ]
  },
  "tmdb_enrich": {
    "title": "TMDB details",
    "body": [
      "Fills in show titles, episode names, descriptions, posters and air dates from TMDB for files that came without them.",
      "New files get theirs by themselves after a scan. This is for catching up older files, running again after TMDB changes, or one category at a time."
    ]
  },
  "quarantine": {
    "title": "Converted originals",
    "body": [
      "When Convert replaces a file, the original waits here instead of being deleted. The server clears the ones older than 30 days by itself each night; delete them sooner here."
    ]
  },
  "seq_orphans": {
    "title": "Sequence leftovers",
    "body": [
      "A sequence in the schedule grid remembers where it is, so an interrupted run picks up in place. Deleting the cell leaves that bookmark behind.",
      "Harmless, until you add a cell with the same name and tag, which then starts at the old place. This clears the leftovers."
    ]
  },
  "library_roots": {
    "title": "Library folders",
    "body": [
      "Each kind of content (TV, movies, music…) and the folder it is in, as the server sees it: in Docker, the folder inside the container, not on your computer.",
      "Browse picks a folder the server can see."
    ]
  },
  "transcode_queue": {
    "title": "Conversions",
    "body": [
      "The conversions running or waiting. A show's or a file's conversion is started from its page; this is where they're watched."
    ]
  },
  "lineup_rules": {
    "title": "Lineup",
    "body": [
      "Recurring programming as plain rules: this show, these days, this time, in order. Rules take their hours when the schedule is made.",
      "Hours no rule covers play the fallback content, or the off-air screen when there is none. A one-time change goes on the Overrides tab."
    ]
  },
  "lineup_rule_actions": {
    "title": "Pause, Start over, Delete",
    "body": [
      "<strong>Pause</strong> keeps a rule (and its episode position) without airing it. Changing its days or time never resets where a show is up to; only <strong>Start over</strong> does.",
      "<strong>Delete</strong> removes the rule and its position."
    ]
  },
  "signoff_hours": {
    "title": "Sign-off hours",
    "body": [
      "When the station goes dark. <strong>Sign-off</strong> plays the station's sign-off video first, then off-air.",
      "<strong>Back on air</strong> leaves the hours unprogrammed: filler airs there until a rule claims them. Like rules, a change airs once the schedule is made again."
    ]
  },
  "lineup_preview": {
    "title": "Preview",
    "body": [
      "A real schedule made on a throwaway copy, with paused and converted rules included; nothing on the air is touched.",
      "Colored blocks come from rules, grey from the station's own programming, red is off-air."
    ]
  },
  "lineup_grid": {
    "title": "The week",
    "body": [
      "Click a rule to highlight its hours, or a colored hour to jump to its rule.",
      "Grey hours are the station's own programming (for context); rules take them over when the schedule is made. Hatched hours have nothing programmed at all."
    ]
  },
  "burn_subs": {
    "title": "Burn in subtitles",
    "body": [
      "Off (the default): subtitles inside the files don't show in the browser stream.",
      "On: the first subtitle track is drawn into the picture for everyone watching. Turning subtitles on per viewer isn't possible yet."
    ]
  },
  "bump_theme": {
    "title": "Themed bumps",
    "body": [
      "When the schedule is made, every station with a <code>bumps/&lt;station&gt;/&lt;theme&gt;/</code> folder plays bumps from there during these dates. Stations without that folder are unaffected."
    ]
  },
  "stream_height": {
    "title": "Picture height",
    "body": [
      "The tallest picture the stream sends. The width follows each movie's own shape, so a 4:3 movie stays 4:3 with no extra bars.",
      "720 is plenty in a browser; 1080 takes about twice the processor."
    ]
  },
  "stream_bitrate": {
    "title": "Video bitrate",
    "body": [
      "Kilobits per second. Higher is better quality and more data, and a little more processor.",
      "3000 is a good 720 default; 5000 for 1080, or for content with a lot of motion."
    ]
  },
  "stream_idle": {
    "title": "Idle timeout",
    "body": [
      "How long a stream nobody is watching is kept before it is stopped. Longer forgives a closed tab or a dropped connection.",
      "Movies wait longer than Live TV (5 minutes against 1) because people pause a movie and walk off."
    ]
  },
  "program_guide": {
    "title": "Program Guide",
    "body": [
      "A printable guide in the style of a 1980s listings magazine, made from your schedule and library details.",
      "Preview it here, download the PDF, or choose the booklet layout to fold and staple."
    ]
  },
  "schedule_grid": {
    "title": "Schedule",
    "body": [
      "Paint the weekly grid of a standard station, then make its schedule from it.",
      "Playlist stations don't use the grid: they shuffle their folder by themselves. Pick one from the list and use Generate or Wipe directly."
    ]
  },
  "sequences": {
    "title": "Sequences",
    "body": [
      "The ordered runs of episodes the schedule grid plays. A sequence is made from a station's Catalog tab; here every one is listed, to rescan or to move its position."
    ]
  },
  "station_banner": {
    "title": "Channel banner",
    "body": [
      "Shown for a moment when someone tunes to the channel, like a cable channel's \"now showing\" banner.",
      "A standard station shows the program's own details and uses the title and subtitle here only between programs. Other kinds of station always show these.",
      "Game-rental slots fill these in themselves (the console and the game); set them only for an idle slot."
    ]
  },
  "mv_strap": {
    "title": "Music video info",
    "body": [
      "For channels that play music videos: a lower-third with the song, artist, album, label and director for the first and last 15 seconds of each one. Specials and in-betweens show nothing.",
      "The details are fetched by themselves (IMVDb and MusicBrainz)."
    ]
  },
  "station_pools": {
    "title": "Commercial pools",
    "body": [
      "Each folder at the top of your commercials folder is a pool; tick the ones this station may draw from.",
      "The commercials loose in the commercials folder are the default pool, ticked unless another pool is."
    ]
  },
  "guide_cards": {
    "title": "Guide cards",
    "body": [
      "Shown in the top half of the Guide when nothing is on. Each card is a picture and a line of text, in order: picture 1 with text 1, and so on.",
      "With no pictures, the Krevon card shows your text. Put your own pictures in <code>runtime/guide_images/</code>; + Add adds a card."
    ]
  },
  "station_streams": {
    "title": "Streams",
    "body": [
      "One entry per stream. The channel rotates through them, each for its time in seconds (1200 for 20 minutes). ∞ plays a never-ending livestream without rotating.",
      "The title is a note for you here; it isn't shown on the TV."
    ]
  },
  "station_music_folder": {
    "title": "Music folder",
    "body": [
      "A music channel plays at random from a folder of your music library, laid out as <code>music/&lt;Category&gt;/&lt;Artist&gt;/&lt;Album&gt;/</code>.",
      "Point it at any level: the whole library, a genre, one artist, one album."
    ]
  },
  "tuner_leave_out": {
    "title": "Leaving a channel out",
    "body": [
      "To leave a channel out, open it on the Stations page and switch off <strong>Offer to Plex and Jellyfin</strong> (Live TV section).",
      "Hidden and adult channels are never offered; only channels with a schedule or a playlist can be."
    ]
  },
  "folder_override": {
    "title": "Files in another show's folder",
    "body": [
      "These files are marked in the episode list below.",
      "If it's on purpose (a follow-up show sharing this folder, say), set a per-subfolder override so future scans tag those files correctly."
    ]
  },
  "show_commercials_end": {
    "title": "Commercials at the end",
    "body": [
      "This show plays straight through on every station, with no mid-show breaks: all its commercials air at the end of its block. For shows made without act breaks.",
      "Applies from the next time the schedule is made."
    ]
  },
  "folder_mismatch": {
    "title": "Shows in the wrong folder",
    "body": [
      "Usually details fetched before a fix that need fetching again, or a folder two shows share on purpose.",
      "Review on a row fixes or notes it on the show's page (Set per-subfolder override for shows that share a folder)."
    ]
  },
  "station_logo": {
    "title": "Logo",
    "body": [
      "Shown on the left of the channel banner. Square or 16:9 looks best (the banner crops to fit); 1280×720 is ideal.",
      "Upload adds one from your computer (kept in <code>runtime/channel_logos/</code>). Delete puts an uploaded logo away, unless another station uses it."
    ]
  },
  "coming_up": {
    "title": "Coming Up Next",
    "body": [
      "A Coming Up Next card (the channel's logo, and what's on now, next and later) at the end of each program, instead of end-of-block filler.",
      "Applies from the next time the schedule is made."
    ]
  },
  "coming_up_midshow": {
    "title": "Before the last break",
    "body": [
      "Opens the last commercial break inside each show (shows with two or more breaks) with the same Coming Up Next card, like a network's \"stay tuned\" before the final act. Needs Coming Up Next on.",
      "Applies from the next time the schedule is made."
    ]
  },
  "overrun_bleed": {
    "title": "Long episodes",
    "body": [
      "An episode a few minutes longer than its slot keeps it. The next show starts a little late and makes the time up from its commercials, back on the grid by the next hour.",
      "Off: the long episode takes the next slot instead. Applies from the next time the schedule is made."
    ]
  },
  "tuner_offered": {
    "title": "Offer to Plex and Jellyfin",
    "body": [
      "When the tuner is on (Features › Apps & network › Plex and Jellyfin), this channel is one of those Plex, Jellyfin and other TV apps get.",
      "Hidden and adult channels are never offered."
    ]
  },
  "playlist_dir": {
    "title": "Playlist folder",
    "body": [
      "A folder inside one of your library folders (Library Admin › Folders), given from that folder. Every video in it and its subfolders can play.",
      "It has to be inside a library folder, so the library scan knows its files."
    ]
  },
  "station_bumps": {
    "title": "Bump folder",
    "body": [
      "A folder in your bumps library: the channel plays only the bumps in it. Empty: the folder named after the channel.",
      "A channel without a folder of its own plays the bumps loose in the bumps library; a folder that belongs to no channel is played by none. With no bumps at all, breaks use the channel's Station ID.",
      "Playlist channels need one when bumps are on."
    ]
  }
});
