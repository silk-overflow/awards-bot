# Awards Bot

Collects award nominations then posts one native Discord poll per category.

## Commands

| Who | Command | What it does |
|---|---|---|
| Members | `/nominate` | Pick a category, then pick or type who |
| Members | `/optout` | Opt out of nominations |
| Members | `/awards-info` | Current phase of nominations, nomination deadline, how to take part and the rules |
| Mods | `/awards open-nominations` / `close-nominations` | Turn nominations on or off. `days` sets a deadline, after which nominations close on their own |
| Mods | `/awards status` | Nomination counts, top nominees and finalists per category |
| Mods | `/awards export` | Download nominations and opt-outs |
| Mods | `/awards finalist-add` / `finalist-remove` | Build each poll |
| Mods | `/awards post-polls` | Close nominations and post one poll per category |

Rules: Users have to have been in server for X many days, get one nomination per category, and can't nominate themselves.

Notes:

* `who` is required. As members type, it suggests server members.

* Anyone who used `/optout` is hidden from the suggestions and can't be nominated

* PROTOTYPE only