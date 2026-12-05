"""Discord bot for year-in-review awards."""

import csv
import datetime as dt
import io
import os
import sqlite3
import traceback
from collections import Counter

import discord
from discord import app_commands
from dotenv import load_dotenv

# Settings
# Category name: short description shown to members (keep it under ~60 characters)
# Change these to your own awards
CATEGORY_DESCRIPTIONS = {
    "Crashout of the Year": "The most spectacular meltdown of the year",
    "Ban of the Year": "The most memorable banishment of the year",
    "Shitposter of The Year": "Posted the most gloriously pointless content",
    "Best New User": "The best person who joined this year",
    "Best New Relationship": "Enter the name of one person, and the couple will be voted on together",
    "Most Offended User": "Took offense the most often",
    "Most Factually Correct User": "Will tell you when you're wrong, and why",
    "Most Likely to be a Bot": "Suspiciously robotic. We have questions.",
    "Best Character Development of The Year": "Grew and changed the most this year",
    "Desperation Special Honoree": "Tried the hardest, for better or worse",
    "Honorable Mention": "Just deserves a shoutout that fits nowhere else",
}
CATEGORIES = list(CATEGORY_DESCRIPTIONS)
MIN_FINALISTS = 3  # A category needs this many finalists to get a poll

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
GUILD_ID = os.getenv("GUILD_ID", "").strip()
if not TOKEN or not GUILD_ID.isdigit():
    raise SystemExit("Fill in DISCORD_TOKEN and GUILD_ID in .env first.")
GUILD = discord.Object(id=int(GUILD_ID))
MIN_DAYS_IN_SERVER = int(os.getenv("MIN_DAYS_IN_SERVER", "30"))
MOD_LOG_ID = int(os.getenv("MOD_LOG_CHANNEL_ID") or 0)

db = sqlite3.connect(os.path.join(HERE, "awards.db"))
db.executescript(
    """
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS nominations (
        id INTEGER PRIMARY KEY,
        category TEXT NOT NULL,
        nominee TEXT NOT NULL,
        nominee_id INTEGER,
        submitter_id INTEGER NOT NULL,
        submitter_name TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS finalists (
        id INTEGER PRIMARY KEY,
        category TEXT NOT NULL,
        caption TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS optouts (
        user_id INTEGER PRIMARY KEY,
        username TEXT NOT NULL,
        display_name TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """
)

def category_label(category, limit=100):
    # "Name: description", cut to Discord's length limit
    label = f"{category}: {CATEGORY_DESCRIPTIONS[category]}"
    return label if len(label) <= limit else label[: limit - 3] + "..."


CATEGORY_CHOICES = [app_commands.Choice(name=category_label(c), value=c) for c in CATEGORIES]


# Helpers

def now():
    return dt.datetime.now(dt.timezone.utc)


def timestamp():
    return now().isoformat(timespec="seconds")


def get_setting(key):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(key, value):
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    db.commit()


def get_time_setting(key):
    value = get_setting(key)
    return dt.datetime.fromisoformat(value) if value else None


def discord_time(when):
    # Shows in each reader's own time zone, e.g. "December 20, 2026 at 8:00 PM (in 5 days)"
    return f"<t:{int(when.timestamp())}:f> (<t:{int(when.timestamp())}:R>)"


def nominations_open():
    deadline = get_time_setting("nominations_deadline")
    if deadline and now() >= deadline:
        return False
    return get_setting("nominations_open") == "yes"


def normalize(name):
    # "@Bob " becomes "bob"
    return name.strip().lstrip("@").strip().casefold()


def member_label(user):
    # "username (nickname)"
    if user.display_name == user.name:
        return user.name
    return f"{user.name} ({user.display_name})"


def names(member):
    # Username, display name and nickname
    return {normalize(n) for n in (member.name, member.global_name, member.nick) if n}


def find_member(guild, who):
    # Picked ID, or one exact name match
    if who.isdigit() and guild.get_member(int(who)):
        return guild.get_member(int(who))
    matches = [m for m in guild.members if normalize(who) in names(m)]
    return matches[0] if len(matches) == 1 else None


def opted_out(user_id):
    row = db.execute("SELECT 1 FROM optouts WHERE user_id = ?", (user_id,)).fetchone()
    return row is not None


def used_categories(user_id):
    rows = db.execute("SELECT category FROM nominations WHERE submitter_id = ?", (user_id,))
    return {category for (category,) in rows}


def visible_nominations():
    # Skips people who opted out
    return db.execute(
        "SELECT category, nominee, nominee_id, submitter_name, created_at"
        " FROM nominations"
        " WHERE nominee_id IS NULL OR nominee_id NOT IN (SELECT user_id FROM optouts)"
    ).fetchall()


def nominee_key(row):
    # Category plus user ID or typed name
    category, nominee, nominee_id = row[:3]
    return category, str(nominee_id or normalize(nominee))


def finalists_for(category):
    return db.execute(
        "SELECT id, caption FROM finalists WHERE category = ? ORDER BY id", (category,)
    ).fetchall()


def nomination_problem(member, category, nominee):
    # None means allowed
    if not nominations_open():
        return "Nominations aren't open right now."
    joined = member.joined_at
    if MIN_DAYS_IN_SERVER and (
        joined is None or now() - joined < dt.timedelta(days=MIN_DAYS_IN_SERVER)
    ):
        return f"You need to be in the server for {MIN_DAYS_IN_SERVER} days to nominate."
    if category in used_categories(member.id):
        return f"You already nominated someone for {category}."
    if nominee and nominee.id == member.id:
        return "You can't nominate yourself. Pick someone else!"
    if nominee and opted_out(nominee.id):
        return "Unable to nominate this person."
    return None


def spreadsheet_safe(value):
    # Stop spreadsheets treating text as formulas
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def make_csv(header, rows):
    text = io.StringIO()
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows([[spreadsheet_safe(v) for v in row] for row in rows])
    return io.BytesIO(text.getvalue().encode("utf-8-sig"))  # utf-8-sig for Excel


async def reply(interaction, content=None, **kwargs):
    # Only the user sees it
    if interaction.response.is_done():
        await interaction.followup.send(content, ephemeral=True, **kwargs)
    else:
        await interaction.response.send_message(content, ephemeral=True, **kwargs)


async def send_fields(interaction, title, fields, description=None):
    # Split across messages so each stays under Discord's 6000-character embed limit
    embeds = [discord.Embed(title=title, description=description)]
    for name, value in fields:
        value = value if len(value) <= 1024 else value[:1021] + "..."
        embed = embeds[-1]
        if len(embed) + len(name) + len(value) > 5500 or len(embed.fields) >= 25:
            embed = discord.Embed(title=f"{title} (continued)")
            embeds.append(embed)
        embed.add_field(name=name, value=value, inline=False)
    for embed in embeds:
        await reply(interaction, embed=embed)


# Bot

class AwardsBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True  # needed to suggest members
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # Register commands on your server only
        self.tree.copy_global_to(guild=GUILD)
        await self.tree.sync(guild=GUILD)

    async def on_ready(self):
        server = self.get_guild(GUILD.id) or "an unknown server"
        state = "open" if nominations_open() else "closed"
        print(f"Logged in as {self.user} on {server}. Nominations are {state}.")
        if MIN_DAYS_IN_SERVER == 0:
            print("MIN_DAYS_IN_SERVER is 0. Change it before going live.")

    async def on_app_command_completion(self, interaction, command):
        # Post mod commands to the mod log
        if not MOD_LOG_ID or command.parent is not awards:
            return
        channel = self.get_channel(MOD_LOG_ID)
        if channel is None:
            print("Can't find the mod log. Check MOD_LOG_CHANNEL_ID.")
            return
        options = ", ".join(f"{name}: {value}" for name, value in interaction.namespace)
        text = f"{interaction.user.mention} used /{command.qualified_name}"
        if options:
            text += f" ({options})"
        try:
            await channel.send(
                discord.utils.escape_markdown(text), allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden:
            print("No permission to post in the mod log.")


bot = AwardsBot()


@bot.tree.error
async def on_command_error(interaction, error):
    traceback.print_exception(type(error), error, error.__traceback__)
    await reply(interaction, "Something went wrong. Ask a mod to check the bot.")


# Member commands

# Hide categories they already used
async def open_categories(interaction: discord.Interaction, typed: str):
    used = used_categories(interaction.user.id)
    return [
        app_commands.Choice(name=category_label(c), value=c)
        for c in CATEGORIES
        if c not in used and typed.lower() in c.lower()
    ]


# Suggest members, hiding opted-out ones and the person nominating
async def member_suggestions(interaction: discord.Interaction, typed: str):
    typed = normalize(typed)
    if not typed:
        return []
    hidden = {user_id for (user_id,) in db.execute("SELECT user_id FROM optouts")}
    matches = [
        m for m in interaction.guild.members
        if not m.bot and m.id not in hidden and m.id != interaction.user.id and any(typed in n for n in names(m))
    ]
    return [app_commands.Choice(name=member_label(m), value=str(m.id)) for m in matches[:25]]


# Nominate one person per category
@bot.tree.command(description="Nominate someone for a 'Novacord 2026 Best Of' award")
@app_commands.describe(category="Which award?", who="Pick a member, or type a name if they left or got banned")
@app_commands.autocomplete(category=open_categories, who=member_suggestions)
async def nominate(
    interaction: discord.Interaction, category: str, who: app_commands.Range[str, 1, 32]
):
    if category not in CATEGORIES:
        await reply(interaction, "Pick a category from the list.")
        return
    nominee = find_member(interaction.guild, who)
    problem = nomination_problem(interaction.user, category, nominee)
    if problem:
        await reply(interaction, problem)
        return
    if nominee:
        name, nominee_id = member_label(nominee), nominee.id
    else:
        name, nominee_id = who.strip(), None
    db.execute(
        "INSERT INTO nominations"
        " (category, nominee, nominee_id, submitter_id, submitter_name, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (category, name, nominee_id, interaction.user.id, interaction.user.name, timestamp()),
    )
    db.commit()
    print(f"New nomination for {category} from {interaction.user.name}")
    name = discord.utils.escape_markdown(name)
    await reply(interaction, f"You nominated {name} for {category} ({CATEGORY_DESCRIPTIONS[category]}).")


# Popup where they type YES before being opted out
class OptOutConfirm(discord.ui.Modal, title="Opt out of the awards"):
    answer = discord.ui.Label(
        text="Type YES to opt out. You can't undo this.",
        component=discord.ui.TextInput(max_length=3),
    )

    async def on_submit(self, interaction: discord.Interaction):
        if self.answer.component.value.strip() != "YES":
            await reply(interaction, "You're not opted out. To opt out, use /optout again and type YES.")
            return
        user = interaction.user
        db.execute(
            "INSERT OR REPLACE INTO optouts (user_id, username, display_name, created_at)"
            " VALUES (?, ?, ?, ?)",
            (user.id, user.name, user.display_name, timestamp()),
        )
        db.commit()
        await reply(interaction, "You're opted out. Nobody can nominate you.")


# Opt out of the awards
@bot.tree.command(description="Opt out of nominations, meaning no one can nominate you. YOU CANNOT UNDO THIS. THIS IS PERMANENT. ")
async def optout(interaction: discord.Interaction):
    if opted_out(interaction.user.id):
        await reply(interaction, "You're already opted out.")
        return
    await interaction.response.send_modal(OptOutConfirm())


# Explain the awards to everyone w /awards-info
@bot.tree.command(name="awards-info", description="How the awards work: current phase, deadline and rules")
async def awards_info(interaction: discord.Interaction):
    polls_channel = get_setting("polls_posted_in")
    voting_ends = get_time_setting("voting_ends")
    deadline = get_time_setting("nominations_deadline")
    if nominations_open():
        until = f"until {discord_time(deadline)}" if deadline else "with no end date set yet"
        phase = f"**Nominations are open** {until}."
    elif polls_channel and voting_ends and now() < voting_ends:
        phase = f"**Voting is open** in <#{polls_channel}> until {discord_time(voting_ends)}."
    elif polls_channel:
        phase = f"**Voting has ended.** See the results in <#{polls_channel}>."
    elif deadline and now() >= deadline:
        phase = f"**Nominations closed** {discord_time(deadline)}. Voting starts soon."
    else:
        phase = "**Nominations aren't open right now.** Check back soon."

    embed = discord.Embed(title="Novacord 2026 Best Of awards", description=phase)
    embed.add_field(
        name="How to take part",
        value=(
            "Use `/nominate`, pick a category, then pick a member.\n"
            "Don't want to be nominated? Use `/optout` (this is permanent)."
        ),
        inline=False,
    )
    rules = [
        "No self nominations.",
        "One nomination per category.",
        "Only 1 award per user.",
        "The top nominees in each category are voted on.",
    ]
    if MIN_DAYS_IN_SERVER:
        rules.append(f"You need to be in the server for {MIN_DAYS_IN_SERVER} days to nominate.")
    embed.add_field(name="Rules", value="\n".join(f"- {r}" for r in rules), inline=False)
    await reply(interaction, embed=embed)


# Mod commands. Access: Server Settings > Integrations

awards = app_commands.Group(
    name="awards",
    description="Mod tools",
    default_permissions=discord.Permissions(manage_guild=True),
)


# Turn nominations on
@awards.command(name="open-nominations", description="Let members use /nominate")
@app_commands.describe(days="How many days nominations stay open")
async def open_nominations(
    interaction: discord.Interaction, days: app_commands.Range[int, 1, 60] = None
):
    set_setting("nominations_open", "yes")
    if days:
        deadline = now() + dt.timedelta(days=days)
        set_setting("nominations_deadline", deadline.isoformat(timespec="seconds"))
        await reply(interaction, f"Nominations are open until {discord_time(deadline)}.")
    else:
        set_setting("nominations_deadline", "")
        await reply(interaction, "Nominations are open with no end date.")


# Turn nominations off
@awards.command(name="close-nominations", description="Stop accepting nominations")
async def close_nominations(interaction: discord.Interaction):
    set_setting("nominations_open", "no")
    await reply(interaction, "Nominations are closed.")


# Show nomination counts and top nominees
@awards.command(name="status-of-nominations", description="Nomination counts and top nominees for each category")
async def status_of_nominations(interaction: discord.Interaction):
    rows = visible_nominations()
    counts = Counter(row[0] for row in rows)
    # Count each nominee once per category (same person typed differently counts together)
    times = Counter(nominee_key(row) for row in rows)
    shown_name = {nominee_key(row): row[1] for row in rows}
    (optout_count,) = db.execute("SELECT COUNT(*) FROM optouts").fetchone()
    state = "open" if nominations_open() else "closed"

    fields = []
    for category in CATEGORIES:
        lines = [f"{counts[category]} nominations"]
        top = sorted(
            (key for key in times if key[0] == category),
            key=lambda key: (-times[key], shown_name[key].casefold()),
        )[:10] # Shows the top 10 nominees per category by number of votes
        if top:
            lines.append("**Top nominees:**")
            for number, key in enumerate(top, start=1):
                name = discord.utils.escape_markdown(shown_name[key])
                lines.append(f"{number}. {name} ({times[key]})")
        fields.append((category, "\n".join(lines)))

    description = f"Nominations are {state}. {optout_count} member(s) opted out."
    await send_fields(interaction, "Nominations status", fields, description)


# Download nominations as spreadsheets
@awards.command(name="export", description="Download nominations and opt-outs")
async def export(interaction: discord.Interaction):
    rows = visible_nominations()
    (total,) = db.execute("SELECT COUNT(*) FROM nominations").fetchone()
    optouts = db.execute(
        "SELECT username, display_name, created_at FROM optouts ORDER BY created_at"
    ).fetchall()

    # Group by category, most-nominated first
    times = Counter(nominee_key(row) for row in rows)
    order = {c: i for i, c in enumerate(CATEGORIES)}
    rows.sort(
        key=lambda r: (order.get(r[0], len(order)), -times[nominee_key(r)], nominee_key(r)[1], r[4])
    )

    table = []
    for row in rows:
        category, nominee, nominee_id, submitted_by, submitted_at = row
        not_in_server = "" if nominee_id else "yes"
        table.append(
            (category, nominee, times[nominee_key(row)], not_in_server, submitted_by, submitted_at)
        )

    nominations_file = make_csv(
        ["category", "nominee", "times_nominated", "not_in_server", "submitted_by", "submitted_at"],
        table,
    )
    optouts_file = make_csv(["username", "display_name", "opted_out_at"], optouts)

    message = f"{len(rows)} nominations, {len(optouts)} opt-outs."
    hidden = total - len(rows)
    if hidden:
        message += f" {hidden} left out because the nominee opted out."
    await reply(
        interaction,
        message,
        files=[
            discord.File(nominations_file, filename="nominations.csv"),
            discord.File(optouts_file, filename="optouts.csv"),
        ],
    )

# List who opted out and when
@awards.command(name="optouts", description="List members who opted out")
async def list_optouts(interaction: discord.Interaction):
    rows = db.execute(
        "SELECT username, display_name, created_at FROM optouts ORDER BY created_at"
    ).fetchall()
    if not rows:
        await reply(interaction, "Nobody has opted out.")
        return

    # Stop at 1000 characters, have to export to see the rest
    lines, length = [], 0
    for username, display_name, created_at in rows:
        name = username if display_name == username else f"{username} ({display_name})"
        when = int(dt.datetime.fromisoformat(created_at).timestamp())
        line = f"- {discord.utils.escape_markdown(name)}, <t:{when}:f>"
        length += len(line) + 1
        if length > 1000:
            break
        lines.append(line)

    text = "\n".join(lines)
    if len(lines) < len(rows):
        text += (
            f"\n\n…and {len(rows) - len(lines)} more."
            " Use `/awards export` to see the full list of users who opted out."
        )
    await reply(interaction, embed=discord.Embed(title=f"Opted out ({len(rows)})", description=text))

# Add a poll option
@awards.command(name="finalist-add", description="Add a finalist. The caption becomes a poll option.")
@app_commands.describe(category="Which award", caption=f"What people vote on (max 55 characters)")
@app_commands.choices(category=CATEGORY_CHOICES)
async def finalist_add(
    interaction: discord.Interaction,
    category: app_commands.Choice[str],
    caption: app_commands.Range[str, 1, 55],
):
    finalists = finalists_for(category.value)
    if len(finalists) >= 10:
        await reply(interaction, f"{category.value} already has 10 finalists. Remove one first.")
        return
    caption = caption.strip()
    db.execute("INSERT INTO finalists (category, caption) VALUES (?, ?)", (category.value, caption))
    db.commit()
    number = len(finalists) + 1
    await reply(interaction, f"Added to {category.value} as #{number}: {discord.utils.escape_markdown(caption)}")


# Remove a poll option
@awards.command(name="finalist-remove", description="Remove a finalist (numbers are in /awards status-of-finalists)")
@app_commands.describe(category="Which award", number="The finalist's number in /awards status-of-finalists")
@app_commands.choices(category=CATEGORY_CHOICES)
async def finalist_remove(
    interaction: discord.Interaction,
    category: app_commands.Choice[str],
    number: app_commands.Range[int, 1, 10],
):
    finalists = finalists_for(category.value)
    if number > len(finalists):
        await reply(interaction, f"{category.value} only has {len(finalists)} finalist(s).")
        return
    finalist_id, caption = finalists[number - 1]
    db.execute("DELETE FROM finalists WHERE id = ?", (finalist_id,))
    db.commit()
    await reply(interaction, f"Removed from {category.value}: {discord.utils.escape_markdown(caption)}")


# Show each poll and its finalists without posting anything
@awards.command(name="status-of-finalists", description="Status of finalists for each category. Using `/awards post-polls` will post these!")
async def status_of_finalists(interaction: discord.Interaction):
    fields = []
    for category in CATEGORIES:
        finalists = finalists_for(category)
        lines = [
            f"{number}. {discord.utils.escape_markdown(caption)}"
            for number, (_, caption) in enumerate(finalists, start=1)
        ]
        if len(finalists) < MIN_FINALISTS:
            lines.append(f"*Can't be posted! needs at least {MIN_FINALISTS} Finalists*")
        fields.append((category_label(category, limit=256), "\n".join(lines)))
    await send_fields(interaction, f"Status of Finalists: need at least {MIN_FINALISTS} per category to post", fields)


# Post one poll per category
@awards.command(name="post-polls", description="Close nominations and post one poll per category. WARNING: this will post all polls at once.")
@app_commands.describe(
    channel="Where to post the polls",
    days="How many days voting stays open",
    again="Post another set even if polls were already posted",
)
async def post_polls(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    days: app_commands.Range[int, 1, 14] = 7,
    again: bool = False,
):
    previous = get_setting("polls_posted_in")
    if previous and not again:
        await reply(interaction, f"Polls were already posted in <#{previous}>. Use again: True to post more.")
        return

    ready = [(c, finalists_for(c)) for c in CATEGORIES]
    skipped = [c for c, finalists in ready if len(finalists) < MIN_FINALISTS]
    ready = [(c, finalists) for c, finalists in ready if len(finalists) >= MIN_FINALISTS]
    if not ready:
        await reply(interaction, f"No category has {MIN_FINALISTS} finalists yet.")
        return

    perms = channel.permissions_for(channel.guild.me)
    if not (perms.view_channel and perms.send_messages and perms.send_polls):
        await reply(interaction, f"I need View Channel, Send Messages and Create Polls in {channel.mention}.")
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    set_setting("nominations_open", "no")
    for category, finalists in ready:
        poll = discord.Poll(question=category_label(category, limit=300), duration=dt.timedelta(days=days))
        for _, caption in finalists:
            poll.add_answer(text=caption)
        await channel.send(poll=poll)
        set_setting("polls_posted_in", str(channel.id))
    voting_ends = now() + dt.timedelta(days=days)
    set_setting("voting_ends", voting_ends.isoformat(timespec="seconds"))

    message = f"Posted {len(ready)} poll(s) in {channel.mention} for {days} day(s). Nominations are closed."
    if skipped:
        message += f" Not enough finalists for: {', '.join(skipped)}."
    await reply(interaction, message)


bot.tree.add_command(awards)

if __name__ == "__main__":
    bot.run(TOKEN)