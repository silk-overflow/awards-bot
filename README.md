# Prototype of Awards Bot: v2

Collects award nominations, then posts them as Discord polls. All data collected is downloadable with the Export button on `/awards dashboard`. Members can opt out, mods can easily view who opted out.

## How To Use

i. Use `/awards post-panel` to post the voting dashboard, in any channel you choose, for however many days you choose.

ii. Use `/awards dashboard` to open the voting management dashboard.

iii. When ready to post polls, use command `/awards post-polls`. Polls will be posted in any channel you choose for any length of time you choose


## Commands

| Who | Command | What it does |
|---|---|---|
| Members | `/optout` | Opt out of nominations. A popup asks them to type YES to confirm |
| Mods | `/awards post-panel` | Posts the **Nominations** dashboard in a channel you choose, for however many days you choose |
| Mods | `/awards close-nominations` | Closes nominations before the deadline, this is a 'just-in-case' safeguard feature. Reopen them with `/awards open-nominations` |
| Mods | `/awards open-nominations` | Opens nominations again for however many days you choose |
| Mods | `/awards dashboard` | Opens a private management panel with buttons for nominations, finalists, opt-outs and export |
| Mods | `/awards post-polls` | Close nominations and post all polls at once in a channel you choose, for however many days you choose |

Rules: Users have to have been in server for X many days, get one nomination per category, and can't nominate themselves nor anyone else who opted out

Notes:

* This is version 2 of the rough prototype

* Any member who used `/optout` can not be nominated. As a secondary precaution, `optouts.csv` contains all usernames who opted out, to crossreference against the finalists lists. same with `manualnominations.csv`

* Award categories are easily changed in `bot.py` on Line 21.

* "Finalists" are the users who will be posted in the polls. As a safety feature, all finalists must be manually added.

* I can reprogram to have anonymous voting, by making voting occur inside the bot and not in public Discord polls.

* All the files needed to run the bot are in this repo for easy download. copy-paste the `env.example` for the `.env` file

* Bot uses `View Channel` `Send Messages` `Embed Links` `Send Polls` permissions. It also has `Server Members Intent` turned on in order to find users to nominate.
