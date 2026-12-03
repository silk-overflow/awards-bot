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
CATEGORIES = [
    "Crashout of the Year",
    "Ban of the Year",
    "Shitposter of The Year",
    "Best New User",
    "Desperation Special Honoree",
    "Best New Relationship",
    "Most Offended User",
    "Most Factually Correct User",
    "Honorable Mention",
]
MAX_FINALISTS = 10
CAPTION_LIMIT = 55 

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

CATEGORY_CHOICES = [app_commands.Choice(name=c, value=c) for c in CATEGORIES]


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


def nominations_open():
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
        app_commands.Choice(name=c, value=c)
        for c in CATEGORIES
        if c not in used and typed.lower() in c.lower()
    ]


# Suggest members, hiding opted-out ones
async def member_suggestions(interaction: discord.Interaction, typed: str):
    typed = normalize(typed)
    if not typed:
        return []
    hidden = {user_id for (user_id,) in db.execute("SELECT user_id FROM optouts")}
    matches = [
        m for m in interaction.guild.members
        if not m.bot and m.id not in hidden and any(typed in n for n in names(m))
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
    await reply(interaction, f"You nominated {name} for {category}.")


# Opt out of the awards
@bot.tree.command(description="Opt out of nominations, meaning no one can nominate you. YOU CANNOT UNDO THIS. THIS IS PERMANENT. ")
async def optout(interaction: discord.Interaction):
    user = interaction.user
    db.execute(
        "INSERT OR REPLACE INTO optouts (user_id, username, display_name, created_at)"
        " VALUES (?, ?, ?, ?)",
        (user.id, user.name, user.display_name, timestamp()),
    )
    db.commit()
    await reply(interaction, "You're opted out. Nobody can nominate you.")


# Mod commands. Access: Server Settings > Integrations

awards = app_commands.Group(
    name="awards",
    description="Mod tools",
    default_permissions=discord.Permissions(manage_guild=True),
)


# Turn nominations on
@awards.command(name="open-nominations", description="Let members use /nominate")
async def open_nominations(interaction: discord.Interaction):
    set_setting("nominations_open", "yes")
    await reply(interaction, "Nominations are open.")


# Turn nominations off
@awards.command(name="close-nominations", description="Stop accepting nominations")
async def close_nominations(interaction: discord.Interaction):
    set_setting("nominations_open", "no")
    await reply(interaction, "Nominations are closed.")


# Show counts and finalists
@awards.command(name="status", description="Nomination counts and finalists for each category")
async def status(interaction: discord.Interaction):
    counts = Counter(row[0] for row in visible_nominations())
    (optout_count,) = db.execute("SELECT COUNT(*) FROM optouts").fetchone()
    state = "open" if nominations_open() else "closed"
    embed = discord.Embed(
        title="Awards status",
        description=f"Nominations are {state}. {optout_count} member(s) opted out.",
    )
    for category in CATEGORIES:
        finalists = finalists_for(category)
        lines = [f"{counts[category]} nominations, {len(finalists)}/{MAX_FINALISTS} finalists"]
        for number, (_, caption) in enumerate(finalists, start=1):
            lines.append(f"{number}. {discord.utils.escape_markdown(caption)}")
        embed.add_field(name=category, value="\n".join(lines), inline=False)
    await reply(interaction, embed=embed)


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


# Add a poll option
@awards.command(name="finalist-add", description="Add a finalist. The caption becomes a poll option.")
@app_commands.describe(category="Which award", caption=f"What people vote on (max {CAPTION_LIMIT} characters)")
@app_commands.choices(category=CATEGORY_CHOICES)
async def finalist_add(
    interaction: discord.Interaction,
    category: app_commands.Choice[str],
    caption: app_commands.Range[str, 1, CAPTION_LIMIT],
):
    finalists = finalists_for(category.value)
    if len(finalists) >= MAX_FINALISTS:
        await reply(interaction, f"{category.value} already has {MAX_FINALISTS} finalists. Remove one first.")
        return
    caption = caption.strip()
    db.execute("INSERT INTO finalists (category, caption) VALUES (?, ?)", (category.value, caption))
    db.commit()
    number = len(finalists) + 1
    await reply(interaction, f"Added to {category.value} as #{number}: {discord.utils.escape_markdown(caption)}")


# Remove a poll option
@awards.command(name="finalist-remove", description="Remove a finalist (numbers are in /awards status)")
@app_commands.describe(category="Which award", number="The finalist's number in /awards status")
@app_commands.choices(category=CATEGORY_CHOICES)
async def finalist_remove(
    interaction: discord.Interaction,
    category: app_commands.Choice[str],
    number: app_commands.Range[int, 1, MAX_FINALISTS],
):
    finalists = finalists_for(category.value)
    if number > len(finalists):
        await reply(interaction, f"{category.value} only has {len(finalists)} finalist(s).")
        return
    finalist_id, caption = finalists[number - 1]
    db.execute("DELETE FROM finalists WHERE id = ?", (finalist_id,))
    db.commit()
    await reply(interaction, f"Removed from {category.value}: {discord.utils.escape_markdown(caption)}")


# Post one poll per category
@awards.command(name="post-polls", description="Close nominations and post one poll per category")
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
    skipped = [c for c, finalists in ready if len(finalists) < 2]
    ready = [(c, finalists) for c, finalists in ready if len(finalists) >= 2]
    if not ready:
        await reply(interaction, "No category has 2 finalists yet.")
        return

    perms = channel.permissions_for(channel.guild.me)
    if not (perms.view_channel and perms.send_messages and perms.send_polls):
        await reply(interaction, f"I need View Channel, Send Messages and Create Polls in {channel.mention}.")
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    set_setting("nominations_open", "no")
    for category, finalists in ready:
        poll = discord.Poll(question=category, duration=dt.timedelta(days=days))
        for _, caption in finalists:
            poll.add_answer(text=caption)
        await channel.send(poll=poll)
        set_setting("polls_posted_in", str(channel.id))

    message = f"Posted {len(ready)} poll(s) in {channel.mention} for {days} day(s). Nominations are closed."
    if skipped:
        message += f" Not enough finalists for: {', '.join(skipped)}."
    await reply(interaction, message)


bot.tree.add_command(awards)

if __name__ == "__main__":
    bot.run(TOKEN)