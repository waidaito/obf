import os
import io
import json
import gzip
import asyncio
import threading
import requests
import discord
from discord.ext import commands
from flask import Flask

OBF_API       = "https://t-hngobf.freesrv.com/api/obfuscate"
MAX_INPUT     = 1024 * 1024
DISCORD_LIMIT = 8 * 1024 * 1024
API_TIMEOUT   = 180

intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix=".", intents=intents)


# ---------- Flask (keeps the Render web service alive) ----------

app = Flask(__name__)


@app.route("/")
def index():
    return "Bot is running"


@app.route("/health")
def health():
    return "ok"


def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ---------- API ----------

def _api_sync(code: str) -> str:
    payload = {
        "code": code,
        "antiTamper": True,
        "controlFlow": True,
        "mba": True,
        "junk": True,
    }
    resp = requests.post(OBF_API, json=payload, timeout=API_TIMEOUT)
    text = resp.text
    if resp.status_code != 200:
        try:
            err = json.loads(text).get("error") or text
        except Exception:
            err = text
        raise RuntimeError(str(err)[:500])
    try:
        j = json.loads(text)
        if isinstance(j, dict):
            for key in ("lua", "output", "code", "obfuscated", "result"):
                if isinstance(j.get(key), str) and j[key]:
                    return j[key]
        return text
    except Exception:
        return text


async def call_api(code: str) -> str:
    return await asyncio.to_thread(_api_sync, code)


# ---------- UI helpers (Components V2) ----------

def card(*lines: str, extra=None) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    items = []
    for i, line in enumerate(lines):
        if i:
            items.append(discord.ui.Separator(spacing=discord.SeparatorSpacing.small))
        items.append(discord.ui.TextDisplay(line))
    if extra:
        items.extend(extra)
    view.add_item(discord.ui.Container(*items))
    return view


# ---------- Processing ----------

async def process(interaction: discord.Interaction, code: str):
    raw = code.encode("utf-8")

    if not code.strip():
        await interaction.followup.send(
            view=card("## Error\nNo code provided."), ephemeral=True
        )
        return

    if len(raw) > MAX_INPUT:
        await interaction.followup.send(
            view=card(f"## Error\nCode too large: `{len(raw)/1024/1024:.2f} MB` (max 1 MB)"),
            ephemeral=True,
        )
        return

    msg = await interaction.followup.send(
        view=card("## Obfuscating...\nPlease wait, this can take a while."),
        ephemeral=True,
        wait=True,
    )

    loop = asyncio.get_event_loop()
    start = loop.time()
    try:
        out = await call_api(code)
    except Exception as e:
        await msg.edit(view=card(f"## Error\n```{str(e)[:1500]}```"))
        return

    elapsed = int((loop.time() - start) * 1000)
    data = out.encode("utf-8")
    filename = "obfuscated.lua"

    if len(data) > DISCORD_LIMIT:
        data = gzip.compress(data)
        filename = "obfuscated.lua.gz"

    if len(data) > DISCORD_LIMIT:
        await msg.edit(
            view=card(
                f"## Error\nOutput too large: `{len(data)/1024/1024:.1f} MB` even after compression."
            )
        )
        return

    view = card(
        "## Obfuscation Complete",
        f"**Input** `{len(raw)/1024:.2f} KB`  •  **Output** `{len(data)/1024:.2f} KB`  •  **Time** `{elapsed} ms`",
        extra=[
            discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
            discord.ui.File(f"attachment://{filename}"),
            discord.ui.TextDisplay("-# Only you can see this file"),
        ],
    )

    await msg.edit(view=view, attachments=[discord.File(io.BytesIO(data), filename=filename)])


# ---------- Modal (upload file OR paste code) ----------

class ObfModal(discord.ui.Modal, title="Luau Obfuscator"):
    upload = discord.ui.Label(
        text="Upload file",
        description="A .lua or .txt file (max 1 MB)",
        component=discord.ui.FileUpload(required=False, min_values=0, max_values=1),
    )
    paste = discord.ui.Label(
        text="Or paste code",
        description="Max 4000 characters",
        component=discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=4000,
            placeholder="print('hello world')",
        ),
    )

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)

        files = self.upload.component.values
        if files:
            att = files[0]
            if att.size > MAX_INPUT:
                await interaction.followup.send(
                    view=card(f"## Error\nFile too large: `{att.size/1024/1024:.2f} MB` (max 1 MB)"),
                    ephemeral=True,
                )
                return
            try:
                code = (await att.read()).decode("utf-8", errors="replace")
            except Exception as e:
                await interaction.followup.send(
                    view=card(f"## Error\nCannot read file: `{e}`"), ephemeral=True
                )
                return
        else:
            code = self.paste.component.value or ""

        await process(interaction, code)


# ---------- Panel (single button) ----------

class PanelRow(discord.ui.ActionRow):
    @discord.ui.button(label="Obfuscate", style=discord.ButtonStyle.primary, custom_id="obf:open")
    async def open(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ObfModal())


class Panel(discord.ui.LayoutView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay("# Luau Obfuscator"),
                discord.ui.TextDisplay("Upload a `.lua` / `.txt` file or paste your code, then get it back obfuscated."),
                discord.ui.Separator(spacing=discord.SeparatorSpacing.small),
                discord.ui.TextDisplay("-# Max upload size: 1 MB  •  Only you can see the result"),
                PanelRow(),
            )
        )


# ---------- Bot ----------

@bot.event
async def setup_hook():
    bot.add_view(Panel())


@bot.event
async def on_ready():
    await bot.change_presence(
        activity=discord.Activity(type=discord.ActivityType.watching, name="obfuscate")
    )
    print(f"{bot.user} ready")


@bot.command(name="setobf")
async def setobf(ctx: commands.Context):
    await ctx.send(view=Panel())


if __name__ == "__main__":
    threading.Thread(target=run_flask, daemon=True).start()
    bot.run(os.environ["DISCORD_TOKEN"])
