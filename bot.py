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
from discord.ext import tasks
from dotenv import load_dotenv

# AWARDS NAME
EVENT_NAME = "Novacord 2026 Best Of"

# Category name: short description shown to members (keep it under ~60 characters)
# Can change these to your own awards. I just made stuff up tbh
CATEGORY_DESCRIPTIONS = {
    "Crashout of the Year": "The most spectacular meltdown of the year",
    "Ban of the Year": "The most memorable banishment of the year",
    "Shitposter of The Year": "Posted the most gloriously pointless content",
    "Best New User": "The best person who joined this year",
    "Best New Relationship": "Enter the name of one person, and the couple will be voted on together",
    "Most Likely to be a Bot": "We have questions.",
    "Best Advice Giver": "Gave the best advice, whether you wanted it or not",
    "Best Memes of the Year": "Their taste in memes is unmatched",
    "Desperation Special Honoree": "The user who just wants attention, love, or validation",
    "Novacord's Mascot": "The user who best represents the spirit of Novacord",
    "Biggest Redditor Energy": "The most Reddit-like user",
    "Most Terminally Online": "The user who is constantly posting in Novacord... can you just log off?",
    "Most likely to Bottom": "... no explanation needed.",
    "RnD MVP": "The user with the best contributions to the relationships-and-dating channel.. for better or worse.",
    "Honorable Mention": "Just deserves a shoutout that fits nowhere else",
}
CATEGORIES = list(CATEGORY_DESCRIPTIONS)
MIN_FINALISTS = 3  # A category needs this many finalists to get a poll... I arbitrarily picked 3
MAX_FINALISTS = 10  # Discord polls allow only 10 answers
MAX_CAPTION = 55  # Discord poll answers allow only 55 characters
REPLY_MINUTES = 2  # Private replies delete themselves after this long
DASHBOARD_MINUTES = 5  # The mod dashboard closes after this long
# Keep both under 15. After that Discord won't let the bot delete them

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, ".env"))
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
GUILD_ID = os.getenv("GUILD_ID", "").strip()
if not TOKEN or not GUILD_ID.isdigit():
    raise SystemExit("Fill in DISCORD_TOKEN and GUILD_ID in .env first.")
GUILD = discord.Object(id=int(GUILD_ID))
MIN_DAYS_IN_SERVER = int(os.getenv("MIN_DAYS_IN_SERVER", "30"))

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
    CREATE TABLE IF NOT EXISTS panels (
        message_id INTEGER PRIMARY KEY,
        channel_id INTEGER NOT NULL
    );
    """
)


# Helpers

def shorten(text, limit):
    # Cut to Discord's length limit
    return text if len(text) <= limit else text[: limit - 3] + "..."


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


def time_left(until):
    # Whole days, hours and minutes, e.g. "4 days, 3 hours and 12 minutes"
    minutes = max((until - now()) // dt.timedelta(minutes=1), 0)
    days, minutes = divmod(minutes, 24 * 60)
    hours, minutes = divmod(minutes, 60)
    parts = [
        f"{amount} {unit}" if amount == 1 else f"{amount} {unit}s"
        for amount, unit in ((days, "day"), (hours, "hour"), (minutes, "minute"))
        if amount
    ]
    if not parts:
        return "less than a minute"
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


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


def as_member(guild, user):
    # Their server profile if they're still here, otherwise the plain user
    return guild.get_member(user.id) or user


def opted_out(user_id):
    row = db.execute("SELECT 1 FROM optouts WHERE user_id = ?", (user_id,)).fetchone()
    return row is not None


def used_categories(user_id):
    rows = db.execute("SELECT category FROM nominations WHERE submitter_id = ?", (user_id,))
    return {category for (category,) in rows}


def open_awards(user_id):
    # Categories they haven't nominated in yet
    used = used_categories(user_id)
    return [c for c in CATEGORIES if c not in used]


def award_order(category):
    # Position in CATEGORIES. Awards removed since go last
    return CATEGORIES.index(category) if category in CATEGORIES else len(CATEGORIES)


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
    # None means allowed. Pass None for category or nominee to check before they're chosen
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
    if nominee and nominee.bot:
        return "Bots can't be nominated. Pick a person!"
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


async def reply(interaction, content=None, delete_after=REPLY_MINUTES * 60, **kwargs):
    # Only the user sees it. Deletes itself after delete_after seconds, or never if None
    if interaction.response.is_done():
        message = await interaction.followup.send(content, ephemeral=True, wait=True, **kwargs)
        if delete_after is not None:
            await message.delete(delay=delete_after)  # Waits in the background
    else:
        await interaction.response.send_message(content, ephemeral=True, delete_after=delete_after, **kwargs)


async def report_error(interaction, error):
    # Used by commands, popups and buttons
    traceback.print_exception(type(error), error, error.__traceback__)
    await reply(interaction, "Something went wrong. Ask a mod to check the bot.")


class Popup(discord.ui.Modal):
    async def on_error(self, interaction, error):
        await report_error(interaction, error)


class Buttons(discord.ui.View):
    # Never times out, so it keeps working
    def __init__(self):
        super().__init__(timeout=None)

    async def on_error(self, interaction, error, item):
        await report_error(interaction, error)


########### the Bot itself

class AwardsBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True  # needed to find members by name
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        # Keep the buttons working after a restart
        self.add_view(NominatePanel())
        self.add_view(RemoveButton())
        self.add_dynamic_items(DashButton, DashSelect)
        # Keep the time left on the awards posts current
        refresh_panels.start()
        # Register commands on your server only
        self.tree.copy_global_to(guild=GUILD)
        await self.tree.sync(guild=GUILD)

    async def on_ready(self):
        server = self.get_guild(GUILD.id) or "an unknown server"
        state = "open" if nominations_open() else "closed"
        print(f"Logged in as {self.user} on {server}. Nominations are {state}.")
        if MIN_DAYS_IN_SERVER == 0:
            print("MIN_DAYS_IN_SERVER is 0. Change it before going live.")


bot = AwardsBot()


@bot.tree.error
async def on_command_error(interaction, error):
    await report_error(interaction, error)


############################### Member commands
# The post's button opens the popup voting form

NOMINATE_ID = "awards:nominate"  # Shared by the awards post and "Nominate another" buttons


# Popup nomination form
class NominationForm(Popup, title="Nominate someone"):
    def __init__(self, awards):
        super().__init__()
        self.award = discord.ui.Label(
            text="Award",
            description="Awards you already used aren't listed",
            component=discord.ui.Select(
                placeholder="Pick an award",
                options=[
                    discord.SelectOption(label=c, value=c, description=CATEGORY_DESCRIPTIONS[c][:100])
                    for c in awards
                ],
            ),
        )
        self.who = discord.ui.Label(
            text="Who?",
            component=discord.ui.UserSelect(placeholder="Search for a member", required=False),
        )
        self.typed = discord.ui.Label(
            text="Not in the server anymore?",
            description="Leave Who? empty and type their name here instead",
            component=discord.ui.TextInput(placeholder="Their old username", required=False, max_length=32),
        )
        self.add_item(self.award)
        self.add_item(self.who)
        self.add_item(self.typed)

    async def on_submit(self, interaction: discord.Interaction):
        picked_award = self.award.component.values
        category = picked_award[0] if picked_award else ""
        picked = self.who.component.values
        typed = self.typed.component.value.strip()
        if not normalize(typed):
            typed = ""
        if picked and typed:
            await reply(
                interaction,
                "Pick a member or type a name, not both.",
                **again_button(interaction.user, "Try again"),
            )
            return
        if not picked and not typed:
            await reply(
                interaction,
                "Pick a member, or type a name if they're not in the server.",
                **again_button(interaction.user, "Try again"),
            )
            return
        nominee = as_member(interaction.guild, picked[0]) if picked else find_member(interaction.guild, typed)
        await submit_nomination(interaction, category, nominee, typed)


async def open_form(interaction: discord.Interaction):
    # Check whether they can nominate before showing the form
    problem = nomination_problem(interaction.user, None, None)
    if problem:
        await reply(interaction, problem)
        return
    awards = open_awards(interaction.user.id)
    if not awards:
        await reply(interaction, "You've nominated someone for every award. Thanks for taking part!")
        return
    await interaction.response.send_modal(NominationForm(awards))


async def submit_nomination(interaction: discord.Interaction, category, nominee, typed=""):
    # nominee is a member, a user who left, or None to use the typed name
    if category not in CATEGORIES:
        await reply(interaction, "Pick an award from the list.", **again_button(interaction.user, "Try again"))
        return
    problem = nomination_problem(interaction.user, category, nominee)
    if problem:
        await reply(interaction, problem, **again_button(interaction.user, "Try again"))
        return
    if isinstance(nominee, discord.Member):
        name, nominee_id = member_label(nominee), nominee.id
    elif nominee:
        name, nominee_id = nominee.name, None  # Not in the server anymore, same as a typed name
    else:
        name, nominee_id = typed, None
    db.execute(
        "INSERT INTO nominations"
        " (category, nominee, nominee_id, submitter_id, submitter_name, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (category, name, nominee_id, interaction.user.id, interaction.user.name, timestamp()),
    )
    db.commit()
    print(f"New nomination for {category} from {interaction.user.name}")
    text = f"You nominated {discord.utils.escape_markdown(name)} for {category} ({CATEGORY_DESCRIPTIONS[category]})."
    left = len(open_awards(interaction.user.id))
    text += f" {left} award(s) left." if left else " That was your last one. Thanks for taking part!"
    await reply(interaction, text, **again_button(interaction.user, "Nominate another"))


def again_button(user, label):
    # Reopens the form, if they can still nominate
    if nomination_problem(user, None, None) or not open_awards(user.id):
        return {}
    view = discord.ui.View()
    view.add_item(discord.ui.Button(label=label, style=discord.ButtonStyle.primary, custom_id=NOMINATE_ID))
    view.stop()  # Not kept in memory. NominatePanel handles the click
    return {"view": view}


# Buttons on the awards post
class NominatePanel(Buttons):
    @discord.ui.button(label="Nominate someone", style=discord.ButtonStyle.primary, custom_id=NOMINATE_ID)
    async def nominate_button(self, interaction: discord.Interaction, button):
        await open_form(interaction)

    @discord.ui.button(label="My nominations", style=discord.ButtonStyle.secondary, custom_id="awards:mine")
    async def mine_button(self, interaction: discord.Interaction, button):
        await reply(interaction, embed=my_nominations_embed(interaction.user), **remove_button(interaction.user))

    @discord.ui.button(label="How it works", style=discord.ButtonStyle.secondary, custom_id="awards:info")
    async def info_button(self, interaction: discord.Interaction, button):
        await reply(interaction, embed=info_embed())


def panel_embed(deadline, is_open=True):
    # The awards post. Re-post it if you change the awards
    if not is_open:
        status = "**Nominations are closed.**"
    elif deadline:
        status = f"**Nominations close in {time_left(deadline)}** (<t:{int(deadline.timestamp())}:f>)"
    else:
        status = "**Nominations are open** with no end date."
    lines = "\n".join(f"**{c}**: {CATEGORY_DESCRIPTIONS[c]}" for c in CATEGORIES)
    return discord.Embed(title=f"{EVENT_NAME} awards", description=f"{status}\n\n{lines}"[:4096])


panel_text = {}  # What each awards post shows now, so posts that are up to date aren't edited again


@tasks.loop(minutes=1)
async def refresh_panels():
    # Keeps every awards post showing whether nominations are open and the time left.
    # Posts stay on the list after nominations close, so they show it again if they reopen
    embed = panel_embed(get_time_setting("nominations_deadline"), nominations_open())
    for message_id, channel_id in db.execute("SELECT message_id, channel_id FROM panels").fetchall():
        if panel_text.get(message_id) == embed.description:
            continue
        message = bot.get_partial_messageable(channel_id).get_partial_message(message_id)
        try:
            await message.edit(embed=embed)
            panel_text[message_id] = embed.description
        except (discord.NotFound, discord.Forbidden):
            # Deleted, or the bot can't see it anymore
            db.execute("DELETE FROM panels WHERE message_id = ?", (message_id,))
            db.commit()
        except discord.HTTPException:
            pass  # Discord had a hiccup. Tries again next minute


def my_nominations(user_id):
    # Their nominations in award order: (id, category, nominee)
    rows = db.execute("SELECT id, category, nominee FROM nominations WHERE submitter_id = ?", (user_id,)).fetchall()
    rows.sort(key=lambda row: award_order(row[1]))
    return rows


def my_nominations_embed(user):
    rows = my_nominations(user.id)
    lines = [f"- **{category}**: {discord.utils.escape_markdown(nominee)}" for _, category, nominee in rows]
    embed = discord.Embed(title="Your nominations", description="\n".join(lines) or "You haven't nominated anyone yet.")
    left = open_awards(user.id)
    if left:
        embed.add_field(name=f"Awards left ({len(left)})", value=", ".join(left)[:1024], inline=False)
    return embed


# Popup for removing their own nominations
class RemoveForm(Popup, title="Remove nominations"):
    def __init__(self, rows):
        super().__init__()
        options = [
            discord.SelectOption(label=category[:100], value=str(row_id), description=nominee[:100])
            for row_id, category, nominee in rows[:25]
        ]
        self.pick = discord.ui.Label(
            text="Which ones?",
            description="You can nominate someone else for these awards afterwards",
            component=discord.ui.Select(placeholder="Pick nominations to remove", max_values=len(options), options=options),
        )
        self.add_item(self.pick)

    async def on_submit(self, interaction: discord.Interaction):
        if not nominations_open():
            await reply(interaction, "Nominations are closed, so they can't be removed anymore.")
            return
        # Only their own nominations that still exist
        mine = {str(row_id): category for row_id, category, _ in my_nominations(interaction.user.id)}
        picked = [value for value in self.pick.component.values if value in mine]
        if not picked:
            await reply(interaction, "Those were already removed.")
            return
        db.executemany("DELETE FROM nominations WHERE id = ?", [(int(value),) for value in picked])
        db.commit()
        removed = ", ".join(mine[value] for value in picked)
        print(f"{interaction.user.name} removed nominations for {removed}")
        plural = "s" if len(picked) > 1 else ""
        await reply(
            interaction,
            f"Removed your nomination{plural} for {removed}.",
            **again_button(interaction.user, "Nominate another"),
        )


async def open_remove_form(interaction: discord.Interaction):
    if not nominations_open():
        await reply(interaction, "Nominations are closed, so they can't be removed anymore.")
        return
    rows = my_nominations(interaction.user.id)
    if not rows:
        await reply(interaction, "You haven't nominated anyone yet.")
        return
    await interaction.response.send_modal(RemoveForm(rows))


def remove_button(user):
    # Only while nominations are open and they have some
    if not nominations_open() or not my_nominations(user.id):
        return {}
    view = RemoveButton()
    view.stop()  # Not kept in memory. The RemoveButton added in setup_hook handles the click
    return {"view": view}


class RemoveButton(Buttons):
    @discord.ui.button(label="Remove a nomination", style=discord.ButtonStyle.secondary, custom_id="awards:remove")
    async def remove_nomination(self, interaction: discord.Interaction, button):
        await open_remove_form(interaction)


# Popup where they type YES before being opted out
class OptOutConfirm(Popup, title="Opt out of the awards"):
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
@bot.tree.command(description="Opt out of nominations, meaning no one can nominate you. YOU CANNOT UNDO THIS. THIS IS PERMANENT.")
async def optout(interaction: discord.Interaction):
    if opted_out(interaction.user.id):
        await reply(interaction, "You're already opted out.")
        return
    await interaction.response.send_modal(OptOutConfirm())


def phase_text():
    # Which stage the awards are at. Also shown on the mod dashboard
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
    return phase


def info_embed():
    # What the How it works button shows
    embed = discord.Embed(title=f"{EVENT_NAME} awards", description=phase_text())
    embed.add_field(
        name="How to take part",
        value=(
            "Click **Nominate someone** on the awards post.\n"
            "Changed your mind? Click **My nominations**, then **Remove a nomination**.\n"
            "Don't want to be nominated? Use `/optout` (this is permanent)."
        ),
        inline=False,
    )
    rules = [
        "No self nominations.",
        "Only one nomination per category.",
        "Only 1 award per user.",
        "The top nominees in each category are voted on.",
    ]
    if MIN_DAYS_IN_SERVER:
        rules.append(f"You need to be in the server for {MIN_DAYS_IN_SERVER} days to nominate.")
    embed.add_field(name="Rules", value="\n".join(f"- {r}" for r in rules), inline=False)
    return embed


########### Mod commands. Access: Server Settings > Integrations

awards = app_commands.Group(
    name="awards",
    description="Mod tools",
    default_permissions=discord.Permissions(manage_guild=True),
)


def start_nominations(deadline):
    # Opens nominations. No deadline means no end date. Returns what to tell the mod
    set_setting("nominations_open", "yes")
    if deadline:
        set_setting("nominations_deadline", deadline.isoformat(timespec="seconds"))
        return f"Nominations are open until {discord_time(deadline)}."
    set_setting("nominations_deadline", "")
    return "Nominations are open with no end date."


# Turn nominations off
@awards.command(name="close-nominations", description="Stop accepting nominations")
async def close_nominations(interaction: discord.Interaction):
    set_setting("nominations_open", "no")
    await reply(interaction, "Nominations are closed.")


# Turn nominations back on without posting a new awards message
@awards.command(name="open-nominations", description="Open nominations again without posting a new awards message")
@app_commands.describe(days="How many days nominations stay open. Leave it out for no end date")
async def open_nominations(interaction: discord.Interaction, days: app_commands.Range[int, 1, 60] = None):
    opened = start_nominations(now() + dt.timedelta(days=days) if days else None)
    (posts,) = db.execute("SELECT COUNT(*) FROM panels").fetchone()
    if posts:
        opened += " The awards posts update within a minute."
    else:
        opened += " There's no awards post for members to click. Use /awards post-panel to post one."
    await reply(interaction, opened)


# Post the awards message with the Nominate someone button, then open nominations
@awards.command(name="post-panel", description="Post the awards message with the Nominate someone button and open nominations")
@app_commands.describe(channel="Where to post it", days="How many days nominations stay open")
async def post_panel(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    days: app_commands.Range[int, 1, 60] = None,
):
    perms = channel.permissions_for(channel.guild.me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        await reply(interaction, f"I need View Channel, Send Messages and Embed Links in {channel.mention}.")
        return
    deadline = now() + dt.timedelta(days=days) if days else None
    message = await channel.send(embed=panel_embed(deadline), view=NominatePanel())
    # Only opens once the post went through
    opened = start_nominations(deadline)
    # Remember the post so refresh_panels can update its time left
    db.execute("INSERT INTO panels (message_id, channel_id) VALUES (?, ?)", (message.id, channel.id))
    db.commit()
    await reply(interaction, f"Posted in {channel.mention}: {message.jump_url}\n{opened}")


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
        question = shorten(f"{category}: {CATEGORY_DESCRIPTIONS[category]}", 300)  # Discord's poll question limit
        poll = discord.Poll(question=question, duration=dt.timedelta(days=days))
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


############################ MANAGEMENT DASHBOARD

OPTOUTS_PER_PAGE = 10


@awards.command(name="dashboard", description="Open a private panel with nominations, finalists, opt-outs and export")
async def open_dashboard(interaction: discord.Interaction):
    await reply(interaction, view=dashboard(), delete_after=DASHBOARD_MINUTES * 60)


def dashboard_closes(interaction):
    # A set time after the dashboard was opened
    opened = interaction.message.created_at if interaction.message else now()
    return opened + dt.timedelta(minutes=DASHBOARD_MINUTES)


def dashboard(screen="home", cat=0, page=0):
    # The whole panel for one screen
    if cat >= len(CATEGORIES):
        screen, cat = "home", 0  # The awards changed since this panel was drawn
    if screen == "noms":
        items = nominations_screen()
    elif screen == "nom":
        items = nominees_screen(cat)
    elif screen == "fins":
        items = finalists_screen()
    elif screen == "fin":
        items = award_finalists_screen(cat)
    elif screen == "opts":
        items = optouts_screen(page)
    else:
        items = home_screen()
    view = discord.ui.LayoutView()
    items = [item for item in items if item is not None]  # None is a dropdown with nothing to show
    view.add_item(discord.ui.Container(*items, accent_colour=discord.Colour.gold()))
    view.stop()  # Not kept in memory. DashButton and DashSelect handle the clicks
    return view


def text_block(*lines):
    return discord.ui.TextDisplay("\n".join(lines))


def go(label, screen, cat=0, page=0, main=False):
    # Button that opens another screen
    style = discord.ButtonStyle.primary if main else discord.ButtonStyle.secondary
    return DashButton(screen, cat, page, label=label, style=style)


def award_picker(screen, placeholder, current=None):
    # Dropdown of awards, with each one's nomination or finalist count under its name
    if screen == "nom":
        counts, _, _ = nomination_tally()
        notes = {c: f"{counts[c]} nomination(s)" for c in CATEGORIES}
    else:
        notes = {c: f"{len(finalists_for(c))} finalist(s)" for c in CATEGORIES}
    options = [
        discord.SelectOption(
            label=category[:100], value=str(i), description=notes[category][:100], default=(i == current)
        )
        for i, category in enumerate(CATEGORIES[:25])
    ]
    return discord.ui.ActionRow(DashSelect("pick", screen, placeholder=placeholder, options=options))


def nomination_tally():
    # Nominations per category, how many times each nominee was nominated, and their shown name
    rows = visible_nominations()
    counts = Counter(row[0] for row in rows)
    # Count each nominee once per category (same person typed differently counts together)
    times = Counter(nominee_key(row) for row in rows)
    shown_name = {nominee_key(row): row[1] for row in rows}
    return counts, times, shown_name


def top_nominees(times, shown_name, category, limit=10):
    # (name, times nominated), most nominated first
    top = sorted(
        (key for key in times if key[0] == category),
        key=lambda key: (-times[key], shown_name[key].casefold()),
    )[:limit]
    return [(shown_name[key], times[key]) for key in top]


def optout_rows():
    return db.execute(
        "SELECT username, display_name, created_at FROM optouts ORDER BY created_at"
    ).fetchall()


def optout_line(username, display_name, created_at):
    name = username if display_name == username else f"{username} ({display_name})"
    when = int(dt.datetime.fromisoformat(created_at).timestamp())
    return f"- {discord.utils.escape_markdown(name)}, <t:{when}:f>"


def add_finalists(category, captions):
    # Adds as many as fit. Returns the captions that were added
    room = MAX_FINALISTS - len(finalists_for(category))
    captions = [c.strip() for c in captions if 0 < len(c.strip()) <= MAX_CAPTION]
    added = captions[: max(room, 0)]
    db.executemany("INSERT INTO finalists (category, caption) VALUES (?, ?)", [(category, c) for c in added])
    db.commit()
    return added


# Remove finalists by ID, only ones still in this category
def remove_finalists(category, finalist_ids):
    db.executemany(
        "DELETE FROM finalists WHERE id = ? AND category = ?", [(i, category) for i in finalist_ids]
    )
    db.commit()


# Remove finalists
def finalist_remover(cat):
    finalists = finalists_for(CATEGORIES[cat])[:25]
    if not finalists:
        return None
    options = [
        discord.SelectOption(label=f"{number}. {caption}"[:100], value=str(finalist_id))
        for number, (finalist_id, caption) in enumerate(finalists, start=1)
    ]
    select = DashSelect("remove", "fin", cat, placeholder="Remove finalists", options=options, max_values=len(options))
    return discord.ui.ActionRow(select)


# Management dashboard homescreen w options
def home_screen():
    counts, _, _ = nomination_tally()
    (nominators,) = db.execute("SELECT COUNT(DISTINCT submitter_id) FROM nominations").fetchone()
    ready = sum(len(finalists_for(c)) >= MIN_FINALISTS for c in CATEGORIES)
    (optout_count,) = db.execute("SELECT COUNT(*) FROM optouts").fetchone()
    return [
        text_block(f"## {EVENT_NAME} management dashboard", phase_text()),
        discord.ui.Separator(),
        text_block(
            f"**Nominations:** {sum(counts.values())} from {nominators} member(s)",
            f"**Finalists:** {ready} of {len(CATEGORIES)} awards have enough to post",
            f"**Opted out:** {optout_count} member(s)",
        ),
        discord.ui.ActionRow(
            go("Nominations", "noms", main=True),
            go("Finalists", "fins", main=True),
            go("Opt-outs", "opts", main=True),
            go("Export", "export"),
        ),
    ]


# Nominations screen with counts and top nominees
def nominations_screen():
    counts, times, _ = nomination_tally()
    people = Counter(category for category, _ in times)
    lines = [
        f"- **{category}:** {counts[category]} nomination(s), {people[category]} nominee(s)"
        for category in CATEGORIES
    ]
    return [
        text_block(f"## Nominations ({sum(counts.values())})", *lines),
        award_picker("nom", "See the top nominees for an award"),
        discord.ui.ActionRow(go("Home", "home")),
    ]


# Show the top nominees for one award
def nominees_screen(cat):
    category = CATEGORIES[cat]
    counts, times, shown_name = nomination_tally()
    top = top_nominees(times, shown_name, category)
    lines = [
        f"{number}. {discord.utils.escape_markdown(name)} ({count})"
        for number, (name, count) in enumerate(top, start=1)
    ]
    return [
        text_block(f"## {category}", CATEGORY_DESCRIPTIONS[category], f"{counts[category]} nomination(s)"),
        discord.ui.Separator(),
        text_block("**Top nominees:**", *lines) if lines else text_block("No nominations yet."),
        award_picker("nom", "See another award", current=cat),
        discord.ui.ActionRow(
            go("All awards", "noms"),
            go("Finalists for this award", "fin", cat),
            go("Home", "home"),
        ),
    ]


# Show how many finalists each award has, and whether it's enough to post a poll
def finalists_screen():
    have = {c: len(finalists_for(c)) for c in CATEGORIES}
    lines = []
    for category in CATEGORIES:
        short = MIN_FINALISTS - have[category]
        state = "ready" if short <= 0 else f"needs {short} more"
        lines.append(f"- **{category}:** {have[category]} finalist(s), {state}")
    header = ["## Finalists", f"Each award needs {MIN_FINALISTS} to {MAX_FINALISTS} finalists to get a poll."]
    polls_channel = get_setting("polls_posted_in")
    if polls_channel:
        header.append(f"Polls were posted in <#{polls_channel}>.")
    return [
        text_block(*header),
        discord.ui.Separator(),
        text_block(*lines),
        award_picker("fin", "See the finalists for an award"),
        discord.ui.ActionRow(go("Home", "home")),
    ]


# Finalists screen for one award, with add/remove buttons
def award_finalists_screen(cat):
    category = CATEGORIES[cat]
    finalists = finalists_for(category)
    full = len(finalists) >= MAX_FINALISTS
    info = [f"## {category}", CATEGORY_DESCRIPTIONS[category]]
    polls_channel = get_setting("polls_posted_in")
    if polls_channel:
        info.append(
            f"-# Polls were already posted in <#{polls_channel}>."
            " Changes here only affect polls posted again with `/awards post-polls`."
        )
    # Numbered captions, plus a warning if there aren't enough for a poll
    lines = [
        f"{number}. {discord.utils.escape_markdown(caption)}"
        for number, (_, caption) in enumerate(finalists, start=1)
    ]
    if len(finalists) < MIN_FINALISTS:
        lines.append(f"*Can't be posted! Needs at least {MIN_FINALISTS} finalists*")
    if full:
        lines.append(f"-# This award has {MAX_FINALISTS} finalists, the most a poll can have.")
    buttons = [] if full else [go("Type a finalist", "type", cat, main=True)]
    buttons += [
        go("Nominees for this award", "nom", cat),
        go("All finalists", "fins"),
        go("Home", "home"),
    ]
    return [
        text_block(*info),
        discord.ui.Separator(),
        text_block(*lines),
        finalist_remover(cat),
        award_picker("fin", "See another award", current=cat),
        discord.ui.ActionRow(*buttons),
    ]


# Show the list of opted-out members, with pagination :D
def optouts_screen(page):
    rows = optout_rows()
    pages = (len(rows) + OPTOUTS_PER_PAGE - 1) // OPTOUTS_PER_PAGE or 1
    page = min(page, pages - 1)
    shown = rows[page * OPTOUTS_PER_PAGE : (page + 1) * OPTOUTS_PER_PAGE]
    lines = [optout_line(*row) for row in shown] or ["Nobody has opted out."]
    buttons = []
    if page > 0:
        buttons.append(go("Previous", "opts", page=page - 1))
    if page < pages - 1:
        buttons.append(go("Next", "opts", page=page + 1))
    buttons.append(go("Home", "home"))
    return [
        text_block(f"## Opted out ({len(rows)})", *lines, f"-# Page {page + 1} of {pages}"),
        discord.ui.ActionRow(*buttons),
    ]


def export_files():
    # The spreadsheets for nominations, typed-in nominations and opt-outs. Returns a message and a list of discord.File objects
    rows = visible_nominations()
    (total,) = db.execute("SELECT COUNT(*) FROM nominations").fetchone()
    optouts = optout_rows()

    # Group by category, most-nominated first
    times = Counter(nominee_key(row) for row in rows)
    rows.sort(
        key=lambda r: (award_order(r[0]), -times[nominee_key(r)], nominee_key(r)[1], r[4])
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

    # Names typed in by hand, so no member account is linked. Sorted by name within each award
    # so near-duplicates sit together
    manual = [row for row in rows if not row[2]]
    manual.sort(key=lambda r: (award_order(r[0]), normalize(r[1]), r[4]))
    manual_table = []
    for row in manual:
        category, nominee, _, submitted_by, submitted_at = row
        manual_table.append(
            (category, nominee, normalize(nominee), times[nominee_key(row)], submitted_by, submitted_at)
        )
    manual_file = make_csv(
        ["category", "typed_name", "grouped_as", "times_nominated", "submitted_by", "submitted_at"],
        manual_table,
    )

    message = f"{len(rows)} nominations ({len(manual)} typed in by hand), {len(optouts)} opt-outs."
    hidden = total - len(rows)
    if hidden:
        message += f" {hidden} left out because the nominee opted out."
    files = [
        discord.File(nominations_file, filename="nominations.csv"),
        discord.File(manual_file, filename="manualnominations.csv"),
        discord.File(optouts_file, filename="optouts.csv"),
    ]
    return message, files


async def dashboard_check(interaction):
    # Only the mod who opened the panel can see it, so only allow clicks on private messages
    if not (interaction.message and interaction.message.flags.ephemeral):
        await reply(interaction, "Open the dashboard with /awards dashboard.")
        return False
    # Normally it's gone by now, but a bot restart stops the timer that deletes it
    if now() >= dashboard_closes(interaction):
        await reply(interaction, "This dashboard has closed. Open a new one with /awards dashboard.")
        return False
    return True


class DashButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"awards:dash:(?P<screen>[a-z]+):(?P<cat>\d+):(?P<page>\d+)",
):
    def __init__(self, screen, cat=0, page=0, label=None, style=discord.ButtonStyle.secondary):
        super().__init__(
            discord.ui.Button(label=label, style=style, custom_id=f"awards:dash:{screen}:{cat}:{page}")
        )
        self.screen, self.cat, self.page = screen, cat, page

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["screen"], int(match["cat"]), int(match["page"]))

    async def interaction_check(self, interaction):
        return await dashboard_check(interaction)

    async def callback(self, interaction):
        try:
            if self.screen == "type" and self.cat < len(CATEGORIES):
                await interaction.response.send_modal(FinalistForm(self.cat))
            elif self.screen == "export":
                message, files = export_files()
                await reply(interaction, message, files=files, delete_after=None)  # Kept, so the files can be saved
            else:
                await interaction.response.edit_message(view=dashboard(self.screen, self.cat, self.page))
        except Exception as error:
            await report_error(interaction, error)


class DashSelect(
    discord.ui.DynamicItem[discord.ui.Select],
    template=r"awards:dash-(?P<action>pick|remove):(?P<screen>[a-z]+):(?P<cat>\d+)",
):
    # pick: open an award's screen. remove: take finalists off that award
    def __init__(self, action, screen, cat=0, **select_options):
        super().__init__(discord.ui.Select(custom_id=f"awards:dash-{action}:{screen}:{cat}", **select_options))
        self.action, self.screen, self.cat = action, screen, cat

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], match["screen"], int(match["cat"]))

    async def interaction_check(self, interaction):
        return await dashboard_check(interaction)

    async def callback(self, interaction):
        try:
            values = self.item.values
            if self.action == "pick":
                await interaction.response.edit_message(view=dashboard(self.screen, int(values[0])))
                return
            if self.cat >= len(CATEGORIES):
                await interaction.response.edit_message(view=dashboard())
                return
            remove_finalists(CATEGORIES[self.cat], [int(v) for v in values])
            await interaction.response.edit_message(view=dashboard("fin", self.cat))
        except Exception as error:
            await report_error(interaction, error)


# Popup for typing a finalist's caption, opened from the dashboard
class FinalistForm(Popup, title="Add a finalist"):
    def __init__(self, cat):
        super().__init__()
        self.cat = cat
        self.caption = discord.ui.Label(
            text="Caption",
            description=f"What people vote on in {CATEGORIES[cat]}"[:100],
            component=discord.ui.TextInput(max_length=MAX_CAPTION),
        )
        self.add_item(self.caption)

    async def on_submit(self, interaction: discord.Interaction):
        category = CATEGORIES[self.cat]
        caption = self.caption.component.value.strip()
        if not add_finalists(category, [caption]):
            if caption:
                await reply(interaction, f"{category} already has {MAX_FINALISTS} finalists. Remove one first.")
            else:
                await reply(interaction, "The caption can't be blank.")
            return
        if now() >= dashboard_closes(interaction):
            # The dashboard closed while the popup was open, so there's nothing to update
            await reply(interaction, f"Added {discord.utils.escape_markdown(caption)} to {category}. Open /awards dashboard to see it.")
            return
        await interaction.response.edit_message(view=dashboard("fin", self.cat))


bot.tree.add_command(awards)

if __name__ == "__main__":
    bot.run(TOKEN)