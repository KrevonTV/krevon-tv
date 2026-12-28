# Your channels in Plex and Jellyfin

Krevon can act as a TV tuner for Plex, Jellyfin and other TV apps (Emby,
Channels DVR). They then show your channels under Live TV, with your
schedule in their own guide.

## What you get, and what you don't

**You get:**

- The channels exactly as a Krevon TV plays them: shows, commercials,
  bumps and the Coming Up cards.
- Seven days of the schedule in the app's guide, with titles, episode
  names and numbers, descriptions and pictures. Movies are marked as
  movies. An episode's first airing on a channel is marked new; after
  that it is a repeat.
- Recording and pausing, where the app offers them. They are the app's
  features and work as they do with any tuner.

**You don't get:** Krevon's own Guide, PPV, Games, TV Shows, Music,
Weather and Studio channels, the info banner, or the remote. Those need
a Krevon TV.

**Which channels:** stations with a schedule (standard) and playlist
stations. Hidden and adult stations are never offered. To leave out a
station, open it on the **Stations** page and switch off **Offer to Plex
and Jellyfin** (section **Live TV, Plex and Jellyfin**).

**What it costs the server:** every channel someone watches in Plex or
Jellyfin is one live encode, as when a browser watches Live TV. Viewers
of the same channel share one encode, browsers included. The apps see as
many tuners as the server encodes channels at once: **Stream Settings ›
Live TV**, **Concurrent channel cap**. Resolution and bitrate are the
Live TV settings too.

## Switch it on

1. In Krevon, open **Stream Settings** and the tab **Plex & Jellyfin**.
2. Switch on **Offer my channels to Plex and Jellyfin**.
3. The page shows three addresses, each with a **Copy** button:
   - **Tuner**, for Plex and for Jellyfin's HDHomeRun tuner.
   - **Guide (XMLTV)**, the schedule.
   - **Channel list (M3U)**, for apps that take a channel list instead of
     a tuner.

Plex or Jellyfin must reach the server at the address you paste, so
pick the way it does: above the addresses, choose the address you opened
the page with, the server's home-network address (for example
`http://192.168.1.20:7979`) or its Tailscale address. Plex on another
computer in your home takes the home-network one; Plex somewhere else on
your Tailscale network takes the Tailscale one.

Anyone who has the addresses can watch your channels. **New key** makes
new addresses; the old ones stop working, and you paste the new ones
into Plex or Jellyfin again.

**Found by itself.** While the tuner is on, Krevon answers the "is there
a tuner here?" question Plex and Jellyfin ask on the home network, the
way a real network tuner does. Plex's setup and Jellyfin's **Detect My
Devices** can then find **Krevon** without the address being pasted, and
any app on your home network can learn the tuner address that way. It
needs the server and the app on the same network: a Docker install with
the bridge network file, or Plex or Jellyfin in a Docker container on a
bridge network, doesn't hear the question, so paste the address there.

## Plex

Live TV in Plex needs Plex Pass.

1. In Plex, open **Settings › Live TV & DVR** (under Manage) and choose
   **Set Up Plex Tuner**.
2. When Plex finds no device, choose **Don't see your HDHomeRun device?
   Enter its network address manually**, paste the **Tuner** address (the
   whole address) and choose **Connect**.
3. Plex shows **Krevon** with its number of tuners and channels. Choose
   **Have an XMLTV guide on your server? Click here to use it**.
4. Paste the **Guide** address into **XMLTV Guide**, give it a title (for
   example Krevon) and choose **Continue**.
5. Plex matches every channel to the guide by itself. Choose **Continue**.
   Your channels are under **Live TV**, with their logos and the schedule.

## Jellyfin

1. In Jellyfin, open **Dashboard › Live TV**.
2. Choose **Add Tuner Device**, set **Tuner type** to **HD Homerun**, paste
   the **Tuner** address into **Tuner IP Address** (the whole address,
   not only the IP) and choose **Save**.
3. Below the tuners, in the guide data section, choose **Add Provider › XMLTV**,
   paste the **Guide** address into **File or URL** and choose **Save**.
4. Jellyfin reads the guide on its own schedule. To read it now, choose
   **Refresh Guide Data** on the same page.

Your channels are under **Live TV**, with their logos and the schedule.

Jellyfin also takes the **Channel list (M3U)** address as a tuner of type
**M3U Tuner**, if you prefer that.

## Other apps

Emby, Channels DVR and IPTV apps (VLC, TiviMate) take the **Channel list
(M3U)** address and the **Guide** address.

## When something doesn't work

- **"All tuners are in use"** or a channel that won't start: as many
  channels are already being encoded as the server allows (browsers
  count too). Raise **Concurrent channel cap** on **Stream Settings ›
  Live TV** if the server can take it.
- **Plex or Jellyfin can't reach the address:** open it in a browser on
  the same machine as Plex or Jellyfin. The tuner address should show a
  few lines of text starting with `{"FriendlyName":"Krevon"`. If it says
  "Not found", the tuner is off or the key has changed.
- **No guide:** paste the Guide address again and refresh the guide in
  the app. A channel with no schedule built has nothing in the guide.
- **The app's guide shows the old show after a schedule change:**
  Krevon's guide changes at once, but the apps read it on their own
  schedule: Jellyfin once a day by default (and a refresh within an hour
  of the last one reuses its saved copy), Plex on its own schedule too.
  To read it now: Plex, **Settings › Live TV & DVR › Refresh Guide**;
  Jellyfin, **Dashboard › Live TV › Refresh Guide Data**. To have Jellyfin
  read it more often, change the **Refresh Guide** task under **Dashboard
  › Scheduled Tasks**. What plays on the channel is always right; only
  the app's listing lags.
- **Live TV is switched off** on **Stream Settings › Live TV**: Plex and
  Jellyfin can't play channels until it is on.
