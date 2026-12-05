# Awards Bot

Collects award nominations, displays the top nominees, then posts them as Discord polls. All data collected is downloadable with the `export` command. Members can opt out, Mods can easily view who opted out.

## Commands

| Who | Command | What it does |
|---|---|---|
| Members | `/nominate` | Pick a category, then pick or type who |
| Members | `/optout` | Opt out of nominations. A popup asks them to type YES to confirm |
| Members | `/awards-info` | States if nominations are open/closed, nomination deadline, how to take part and the rules |
| Mods | `/awards open-nominations` / `close-nominations` | Turn nominations on for however many days you choose, and turns them off. |
| Mods | `/awards status-of-nominations` | Per category, displays: i. Nomination counts ii. Top nominees |
| Mods | `/awards status-of-finalists` | Displays the finalists as they will appear in the polls |
| Mods | `/awards export` | Download nominations and opt-outs data |
| Mods | `/awards optouts` | List who opted out(username, nickname) and when |
| Mods | `/awards finalist-add` / `finalist-remove` | Build each poll by adding/removing finalists |
| Mods | `/awards post-polls` | Close nominations and post all polls at once in a channel you choose, for however many days you choose |

Rules: Users have to have been in server for X many days, get one nomination per category, and can't nominate themselves nor anyone else who opted out.

Notes:

* This is intended as a rough PROTOTYPE bot only

* Any member who used `/optout` is hidden from the suggestions and can not be nominated. As a secondary precaution, `optout.csv` contains all usernames who opted out, to crossreference against the finalists lists.

* Award categories are easily changed in `bot.py` on Line 18

* "Finalists" are the users who will be posted in the polls. As a safety feature, all finalists must be manually added. 

* View a 'draft' of each poll by using `status-of-finalists`

* I can reprogram to have anonymous voting, by making voting occur inside the bot and not in public Discord polls.

* Everytime someone uses a 'mod' command, it permanently records this action to a mod log(can remove this feature)

* All the files needed to run the bot are in this repo for easy download. copy-paste the `env.example` for the `.env` file