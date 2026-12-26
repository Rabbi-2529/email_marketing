# Going live

What you need: a server with Ubuntu 24.04 (2 processors and 4 GB of memory are enough to start),
a domain, and a mail server for invitations and password links.

## 1. Point the domain at the server

Add an `A` record for the name, such as `mail.example.com`, with the address of the server. Wait
until `ping mail.example.com` shows that address.

## 2. Install

```bash
git clone https://github.com/Rabbi-2529/email_marketing.git
cd email_marketing
sudo bash deploy/install.sh mail.example.com you@example.com
```

It works beside other projects on the same server: it adds its own user, folder, database, Redis
(port 6390), services (`email-*`, port 8140) and Nginx site, installs only what is missing, and
upgrades or restarts nothing that is there. It stops before changing anything if a port, the
domain or a name is already in use, or if something other than Nginx answers on port 80.

It installs PostgreSQL, Redis tools, Nginx and the app, makes strong passwords, and gets the HTTPS
certificate, which then renews itself. At the end it says what is left for you: your root account,
your mail server, a safe copy of `.env`, and a place for backups.

On a server of your own, the firewall should let in only ports 22, 80 and 443. If other projects
run there, look at what they need first:

```bash
sudo ufw allow OpenSSH && sudo ufw allow 'Nginx Full' && sudo ufw enable
```

Once HTTPS has worked for a week, add `HSTS_SECONDS=31536000` to `.env`.

## 3. Before the first customer

- Sign in as root. Make the packages, add the sending server, and send its test.
- Under Password emails, save the mailbox for forgotten passwords. Invitations and sign-up links
  go through it only when ticked there.
- Payments, How companies pay: try a sandbox payment first, then the live store.
- Open an account yourself on the website, and send an email to Gmail and Outlook addresses.
- Close the port of your sending server's admin panel, if it has one.

## Every day

| | |
|---|---|
| Is it up? | `https://mail.example.com/healthz` for an uptime monitor |
| What runs | `systemctl status email-web email-worker email-quick email-beat` |
| What happened | `journalctl -u email-web -u email-worker --since today` |
| Problems | arrive by email at `ADMIN_EMAILS`, at most once an hour each |

## A new version

```bash
cd email_marketing && git pull
sudo bash deploy/update.sh
```

It makes a backup first. A campaign that is on its way stops and goes on where it was.

## Backups

Every night at 02:30: the database and all uploaded files, kept 14 days in
`/srv/email-marketing/backups`. Every Sunday the last one is restored beside the real database and
checked, so you know that it works. A failure shows in `systemctl --failed`.

A backup on the same server is lost together with it. Install `rclone`, set up a storage with
`sudo -u emailapp HOME=/srv/email-marketing rclone config`, and add to `.env`:

```
BACKUP_REMOTE=mystorage:email-backups
```

Keep a copy of `.env` in another safe place. It is not in the backups, because whoever has both
can read every saved password.

To try the last backup now: `sudo bash /srv/email-marketing/app/deploy/test-restore.sh`

To go back to a backup: `sudo bash /srv/email-marketing/app/deploy/restore.sh BACKUP_FOLDER`. What
was there is kept beside it. Read what the script says at the end before you start sending again.

On a new server: install, copy the old `.env` and the backup folder there, then restore.

## When it gets busy

`deploy/load_test.py` shows how many people the server can take. Then, in this order:

1. More memory and processors, with more `--workers` in `email-web.service`.
2. More `-c` in `email-worker.service`, and `CAMPAIGN_LANES` in `.env`, when sending is limited by us
   and not by the sending server.
3. PostgreSQL on a server of its own: change `DATABASE_URL`.
