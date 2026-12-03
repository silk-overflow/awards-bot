# Awards Bot

Collects award nominations then posts one native Discord poll per category.

## Commands

| Who | Command | What it does |
|---|---|---|
| Members | `/nominate` | Pick a category, then pick or type who |
| Members | `/optout` | Opt out of nominations |
| Mods | `/awards open-nominations` / `close-nominations` | Turn nominations on or off |
| Mods | `/awards status` | Nomination counts and finalists per category |
| Mods | `/awards export` | Download nominations and opt-outs as CSV files |
| Mods | `/awards finalist-add` / `finalist-remove` | Build each poll (2 to 10 finalists, 55 characters each) |
| Mods | `/awards post-polls` | Close nominations and post one poll per category |

Rules: Users have to have been in server for X many days, and get one nomination per category.  Once they use it, that category disappears from their `/nominate` list. 

Notes:

* `who` is required. As members type, it suggests server members.

* Anyone who used `/optout` is hidden from the suggestions and can't be nominated, and nominations made before they opted out are left out of the export. 