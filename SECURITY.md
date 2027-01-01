# Security

## Reporting a problem

Report a security problem privately: on GitHub, open the **Security** tab of this repository and choose **Report a
vulnerability**. Please do not open a public issue for it. Leave out photos, names, places, ids, passwords and API keys; the
steps and the version are enough.

One person maintains this project in their spare time, so an answer can take a while. Only the newest version gets fixes.

## Where it is safe to run

Version 0.1 is meant for a home network or a VPN. **Do not open it to the internet.** Nobody outside the project has
checked its security.

- By default only the computer it runs on can reach it. You choose whether other devices can.
- Without HTTPS, the password, the session cookie and your photos cross the network readable. Put your own HTTPS proxy in
  front of it when other devices use it.
- There is one password, and whoever has it sees every photo of the chosen Immich account.

## What it can reach

Have a backup of Immich that you can restore before you run `setup-db`. Only this command uses Immich's own database
password. It creates a login and grants read access to up to ten tables through the built-in Postgres role
`pg_stat_scan_tables`. This lets you restore a backup on a server without the app's login. The tables include file
paths, camera data, locations, people's names and birthdays, face positions, search vectors, stacks and albums.

Members of that role, including monitoring accounts with `pg_monitor`, can also read the tables. Setup names other
logins that would gain access and stops before making changes. Only pass `--allow-other-readers` if you trust them.
Check future memberships yourself. Anyone you add later can gain the same access.

At startup the app checks that transactions start read-only. It refuses table-level `INSERT`, `UPDATE`, `DELETE` or
`TRUNCATE` rights on those tables. It also refuses `SELECT` on any of `user`, `session`, `shared_link`, `system_metadata`,
`api_key` and `face_search` that exist. These checks cover the current login's table rights.

A login can change its read-only setting. If it can create tables and functions in the `public` schema, the app logs
a warning and continues. [Installation](docs/install.md#3-make-the-database-user) explains when setup can remove
that permission. `--undo` drops the login and reverses recorded changes when the last installation releases them.
Older versions kept no record, so their shared grants remain.

**Immich's API, with a key you make.** The key needs three rights: `asset.view`, `asset.read` and `user.read`. The app sends
requests that read, and one kind of search. It changes nothing in Immich.

**The internet: not at all.** The web page loads everything from the app itself.

## What stays on your computer

The app keeps its maps in its own volume: small copies of your photos, places, people's names and captions.
[Privacy and security](docs/privacy.md) has the full list. Treat that
volume and its backups like the photos themselves. Only the app should be able to write to it: whoever can change the saved
models in it can run code in the container.

## Known limits

- Signing out removes the cookie from that browser only. A copied cookie works until nobody used it for 30 days, or until
  you change the password.
- After five wrong passwords the next tries from that address have to wait. A short or leaked password can still be guessed
  with time. The password the app makes for you cannot.

## Taking the access away

Delete the API key in Immich, and follow [Remove](docs/maintenance.md#remove) for the container, the database user and the
volume.
