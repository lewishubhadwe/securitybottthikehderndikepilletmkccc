# language: Python, file: app.py, runtime: Python 3.10+
import os, sys, json, threading, time, requests, re, subprocess
from flask import Flask, request, jsonify
app = Flask(__name__)

BOT_SCRIPT = r'''
import asyncio, time, json, os, traceback
from collections import defaultdict, deque
from datetime import datetime, timedelta
import discord
from discord.ext import commands

BOT_TOKENS = __TOKENS_LIST__
OWNER_ID = __OWNER_ID__
CYAN = 0x00FFFF
ANSI_CYAN = "\x1b[36m"; ANSI_RESET = "\x1b[0m"
START_TIME = time.time()
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "antinuke_state.json")

LIMITS = {"channel_delete":5,"channel_create":5,"role_delete":3,"role_create":3,
          "ban":5,"kick":5,"webhook_create":3,"bot_add":1,"role_escalation":1,
          "integration_create":1,"emoji_delete":5,"sticker_delete":5,
          "guild_update":1,"unban":3,"mass_role":1}
WINDOW = 5
LONG_WINDOW = 3600; LONG_LIMIT = 20
BETRAY_WINDOW = 12*3600; BETRAY_LIMIT = 2
FRESH_SECS = 10

action_times = defaultdict(lambda: defaultdict(deque))
betray_times = defaultdict(lambda: defaultdict(lambda: defaultdict(deque)))
betray_total = defaultdict(lambda: defaultdict(deque))
whitelist = defaultdict(set)
lockdown_guilds = set()

DANGEROUS = {"administrator","manage_guild","manage_roles","manage_channels",
             "ban_members","kick_members","manage_webhooks","mention_everyone"}

def clog(m): print(f"{ANSI_CYAN}[ANTINUKE]{ANSI_RESET} {m}")

def save_state():
    try:
        d = {"betray": {str(g):{str(u):{a:list(dd) for a,dd in acts.items()} for u,acts in us.items()} for g,us in betray_times.items()},
             "betray_total": {str(g):{str(u):list(dd) for u,dd in us.items()} for g,us in betray_total.items()},
             "nuke": {str(g):{a:list(dd) for a,dd in acts.items()} for g,acts in action_times.items()},
             "wl": {str(g):list(s) for g,s in whitelist.items()},
             "lockdown": list(lockdown_guilds)}
        json.dump(d, open(STATE_FILE,"w"))
    except Exception as e: clog(f"save fail {e}")

def load_state():
    if not os.path.exists(STATE_FILE): return
    try:
        d = json.load(open(STATE_FILE))
        for g,us in d.get("betray",{}).items():
            for u,acts in us.items():
                for a,ts in acts.items(): betray_times[int(g)][int(u)][a].extend(ts)
        for g,us in d.get("betray_total",{}).items():
            for u,ts in us.items(): betray_total[int(g)][int(u)].extend(ts)
        for g,acts in d.get("nuke",{}).items():
            for a,ts in acts.items(): action_times[int(g)][a].extend(ts)
        for g,ids in d.get("wl",{}).items(): whitelist[int(g)].update(ids)
        lockdown_guilds.update(d.get("lockdown", []))
    except Exception as e: clog(f"load fail {e}")

def fresh(e): return (datetime.utcnow()-e.created_at.replace(tzinfo=None)).total_seconds() <= FRESH_SECS

def bump(gid, action, uid):
    if uid == OWNER_ID: return False
    now = time.time(); dq = action_times[gid][action]; dq.append(now)
    while dq and dq[0] < now-WINDOW: dq.popleft()
    short_trip = len(dq) > LIMITS.get(action,999)
    ldq = action_times[gid]["long_"+action]; ldq.append(now)
    while ldq and ldq[0] < now-LONG_WINDOW: ldq.popleft()
    long_trip = len(ldq) > LONG_LIMIT
    save_state()
    return short_trip or long_trip

def betray_bump(gid, action, uid):
    if uid not in whitelist[gid]: return False
    now = time.time()
    dq = betray_times[gid][uid][action]; dq.append(now)
    while dq and dq[0] < now-BETRAY_WINDOW: dq.popleft()
    tdq = betray_total[gid][uid]; tdq.append(now)
    while tdq and tdq[0] < now-BETRAY_WINDOW: tdq.popleft()
    save_state()
    return len(tdq) >= BETRAY_LIMIT

async def emergency_lockdown(guild):
    for role in guild.roles:
        if role == guild.default_role or role >= guild.me.top_role or role.is_bot_managed(): continue
        try:
            perms = role.permissions
            for p in DANGEROUS: setattr(perms, p, False)
            await role.edit(permissions=perms, reason="Emergency lockdown")
        except Exception: pass
    for ch in guild.channels:
        try: await ch.set_permissions(guild.default_role, send_messages=False, reason="Lockdown")
        except Exception: pass
    lockdown_guilds.add(guild.id); save_state()
    clog(f"LOCKDOWN {guild.name}")

async def punish(guild, uid, action):
    m = guild.get_member(uid)
    if not m or m.id == guild.owner_id: return
    if m.top_role >= guild.me.top_role:
        clog(f"HIERARCHY {m} {action} — lockdown"); await emergency_lockdown(guild); return
    try:
        await m.ban(reason=f"Anti-nuke: {action}"); clog(f"banned {m} {action}")
    except discord.Forbidden:
        try: await m.kick(reason=f"Anti-nuke: {action}")
        except discord.Forbidden:
            clog(f"TOTAL FAIL {m} — lockdown"); await emergency_lockdown(guild)

async def betray_punish(guild, uid, action):
    whitelist[guild.id].discard(uid); save_state()
    m = guild.get_member(uid)
    if not m or m.id == guild.owner_id: return
    removable = [r for r in m.roles
                 if r != guild.default_role and not r.is_bot_managed()
                 and not r.managed and r < guild.me.top_role]
    if removable:
        try:
            await m.remove_roles(*removable, reason=f"Anti-betray: {action}")
            clog(f"stripped {len(removable)} role(s) from {m}")
        except discord.Forbidden:
            clog(f"role strip blocked on {m}")
    if m.top_role >= guild.me.top_role:
        clog(f"HIERARCHY {m} {action} — lockdown"); await emergency_lockdown(guild); return
    try:
        await m.ban(reason=f"Anti-betray: {action} (roles stripped)")
        clog(f"BETRAY ban {m} {action}")
        try:
            await guild.owner.send(
                f"🚨 Anti-betray: {m} tripped {action} in {guild.name} — "
                f"whitelist revoked, {len(removable)} role(s) stripped, banned.")
        except Exception: pass
    except discord.Forbidden:
        try: await m.kick(reason=f"Anti-betray: {action} (roles stripped)")
        except discord.Forbidden:
            clog(f"ban/kick blocked — lockdown"); await emergency_lockdown(guild)

def build_client(token):
    intents = discord.Intents.default()
    intents.message_content = True; intents.members = True; intents.guilds = True
    client = commands.Bot(command_prefix="!", intents=intents, help_command=None)

    async def audit_check(guild, key, audit_action):
        try:
            async for e in guild.audit_logs(limit=1, action=audit_action):
                if e.user.id == client.user.id or not fresh(e): return
                uid = e.user.id
                if uid in whitelist[guild.id]:
                    if betray_bump(guild.id, key, uid): await betray_punish(guild, uid, key); return
                if bump(guild.id, key, uid): await punish(guild, uid, key)
                return
        except Exception: pass

    @client.event
    async def on_ready():
        print(f"{ANSI_CYAN}[READY]{ANSI_RESET} {client.user}")
        asyncio.create_task(prune_watcher())

    async def prune_watcher():
        await client.wait_until_ready()
        while not client.is_closed():
            for g in client.guilds:
                try:
                    async for e in g.audit_logs(limit=1, action=discord.AuditLogAction.member_prune):
                        if e.user.id == client.user.id or not fresh(e): continue
                        uid = e.user.id
                        if uid in whitelist[g.id] and betray_bump(g.id, "prune", uid):
                            await betray_punish(g, uid, "prune")
                except Exception: pass
            await asyncio.sleep(30)

    @client.event
    async def on_guild_channel_delete(ch): await audit_check(ch.guild, "channel_delete", discord.AuditLogAction.channel_delete)
    @client.event
    async def on_guild_channel_create(ch): await audit_check(ch.guild, "channel_create", discord.AuditLogAction.channel_create)
    @client.event
    async def on_guild_role_delete(r): await audit_check(r.guild, "role_delete", discord.AuditLogAction.role_delete)
    @client.event
    async def on_guild_role_create(r): await audit_check(r.guild, "role_create", discord.AuditLogAction.role_create)
    @client.event
    async def on_member_ban(g, u): await audit_check(g, "ban", discord.AuditLogAction.ban)

    @client.event
    async def on_member_remove(member):
        g = member.guild
        try:
            async for e in g.audit_logs(limit=1, action=discord.AuditLogAction.kick):
                if e.user.id == client.user.id or e.target.id != member.id or not fresh(e): return
                uid = e.user.id
                if uid in whitelist[g.id]:
                    if betray_bump(g.id, "kick", uid): await betray_punish(g, uid, "kick"); return
                if bump(g.id, "kick", uid): await punish(g, uid, "kick")
                return
        except Exception: pass

    @client.event
    async def on_guild_role_update(before, after):
        b = {p for p,v in before.permissions if v and p in DANGEROUS}
        a = {p for p,v in after.permissions if v and p in DANGEROUS}
        if a - b: await audit_check(after.guild, "role_escalation", discord.AuditLogAction.role_update)

    @client.event
    async def on_guild_channel_update(before, after):
        if before.overwrites != after.overwrites:
            await audit_check(after.guild, "role_escalation", discord.AuditLogAction.channel_update)

    @client.event
    async def on_guild_update(before, after):
        if before.vanity_url_code != after.vanity_url_code or before.name != after.name or before.icon != after.icon:
            await audit_check(after, "guild_update", discord.AuditLogAction.guild_update)

    @client.event
    async def on_member_join(member):
        if not member.bot: return
        g = member.guild
        try:
            async for e in g.audit_logs(limit=1, action=discord.AuditLogAction.bot_add):
                if e.user.id == client.user.id or not fresh(e): return
                try: await member.ban(reason="Anti-nuke: unauthorized bot")
                except discord.Forbidden: clog(f"cannot ban bot {member}")
                uid = e.user.id
                if uid != OWNER_ID and uid != g.owner_id: await punish(g, uid, "bot_add")
                return
        except Exception: pass

    @client.event
    async def on_message(message):
        if message.author.bot or not message.guild: return
        uid = message.author.id
        g = message.guild
        mentions_special = message.mention_everyone or "@here" in message.content
        if mentions_special and uid in whitelist[g.id] and uid != OWNER_ID:
            if betray_bump(g.id, "mass_mention", uid):
                await betray_punish(g, uid, "mass_mention")
                try: await message.delete()
                except Exception: pass
                return
        await client.process_commands(message)

    @client.command(name="antinuke")
    async def antinuke(ctx, sub: str = None):
        if ctx.author.id != OWNER_ID: return
        if sub == "status":
            e = discord.Embed(title="Anti-Nuke (always on)", color=CYAN)
            for k,v in LIMITS.items(): e.add_field(name=k, value=f"{v}/{WINDOW}s, 20/hr", inline=True)
            e.add_field(name="Whitelist", value=len(whitelist[ctx.guild.id]))
            e.add_field(name="Betray leash", value=f"{BETRAY_LIMIT} destructive / 12h")
            e.add_field(name="Lockdown", value=ctx.guild.id in lockdown_guilds)
            await ctx.reply(embed=e)
        else: await ctx.reply(embed=discord.Embed(description="`!antinuke status`", color=CYAN))

    @client.command(name="wl")
    async def wl(ctx, sub: str = None, member: discord.Member = None):
        if ctx.author.id != OWNER_ID: return
        gid = ctx.guild.id
        if sub == "add" and member: whitelist[gid].add(member.id); save_state(); await ctx.reply(embed=discord.Embed(description=f"Added {member.mention}", color=CYAN))
        elif sub == "remove" and member: whitelist[gid].discard(member.id); save_state(); await ctx.reply(embed=discord.Embed(description=f"Removed {member.mention}", color=CYAN))
        elif sub == "list": await ctx.reply(embed=discord.Embed(title="Whitelist", description="\n".join(f"<@{i}>" for i in whitelist[gid]) or "empty", color=CYAN))
        else: await ctx.reply(embed=discord.Embed(description="`!wl add/remove/list`", color=CYAN))

    @client.command(name="lockdown")
    async def lockdown(ctx):
        if ctx.author.id != OWNER_ID: return
        await emergency_lockdown(ctx.guild)
        await ctx.reply(embed=discord.Embed(title="🔒 LOCKDOWN", color=CYAN))

    @client.command(name="unlockdown")
    async def unlockdown(ctx):
        if ctx.author.id != OWNER_ID: return
        for ch in ctx.guild.channels:
            try: await ch.set_permissions(ctx.guild.default_role, send_messages=None)
            except Exception: pass
        lockdown_guilds.discard(ctx.guild.id); save_state()
        await ctx.reply(embed=discord.Embed(description="🔓 Unlocked", color=CYAN))

    @client.command(name="kick")
    async def kick(ctx, m: discord.Member = None, *, r="no reason"):
        if ctx.author.id != OWNER_ID or not m: return
        await m.kick(reason=r); await ctx.reply(embed=discord.Embed(description=f"Kicked {m}", color=CYAN))

    @client.command(name="ban")
    async def ban(ctx, m: discord.Member = None, *, r="no reason"):
        if ctx.author.id != OWNER_ID or not m: return
        await m.ban(reason=r); await ctx.reply(embed=discord.Embed(description=f"Banned {m}", color=CYAN))

    @client.command(name="purge")
    async def purge(ctx, n: int = 10):
        if ctx.author.id != OWNER_ID: return
        await ctx.channel.purge(limit=n+1); await ctx.send(embed=discord.Embed(description=f"Purged {n}", color=CYAN), delete_after=5)

    @client.command(name="timeout")
    async def timeout(ctx, m: discord.Member = None, mins: int = 10):
        if ctx.author.id != OWNER_ID or not m: return
        await m.timeout(discord.utils.utcnow()+timedelta(minutes=mins)); await ctx.reply(embed=discord.Embed(description=f"Timed out {m} {mins}m", color=CYAN))

    @client.command(name="ping")
    async def ping(ctx):
        if ctx.author.id != OWNER_ID: return
        s=time.time(); msg=await ctx.reply(embed=discord.Embed(description="🏓", color=CYAN)); ms=round((time.time()-s)*1000)
        await msg.edit(embed=discord.Embed(description=f"🏓 {ms}ms | ws {round(client.latency*1000)}ms", color=CYAN))

    @client.command(name="uptime")
    async def uptime(ctx):
        if ctx.author.id != OWNER_ID: return
        up=int(time.time()-START_TIME); h,r=divmod(up,3600); m,s=divmod(r,60)
        await ctx.reply(embed=discord.Embed(description=f"⏱ {h}h {m}m {s}s", color=CYAN))

    @client.command(name="serverinfo")
    async def serverinfo(ctx):
        if ctx.author.id != OWNER_ID: return
        g=ctx.guild; e=discord.Embed(title=g.name, color=CYAN)
        e.add_field(name="Members", value=g.member_count); e.add_field(name="Channels", value=len(g.channels)); e.add_field(name="Roles", value=len(g.roles))
        await ctx.reply(embed=e)

    @client.command(name="userinfo")
    async def userinfo(ctx, m: discord.Member = None):
        if ctx.author.id != OWNER_ID: return
        u=m or ctx.author; e=discord.Embed(title=str(u), color=CYAN)
        e.add_field(name="ID", value=u.id); e.add_field(name="Created", value=u.created_at.strftime("%Y-%m-%d"))
        e.set_thumbnail(url=u.display_avatar.url); await ctx.reply(embed=e)

    @client.command(name="roleinfo")
    async def roleinfo(ctx, r: discord.Role = None):
        if ctx.author.id != OWNER_ID or not r: return
        e=discord.Embed(title=r.name, color=r.color.value or CYAN); e.add_field(name="ID", value=r.id); e.add_field(name="Members", value=len(r.members))
        await ctx.reply(embed=e)

    @client.command(name="avatar")
    async def avatar(ctx, m: discord.Member = None):
        if ctx.author.id != OWNER_ID: return
        await ctx.reply(embed=discord.Embed(color=CYAN).set_image(url=(m or ctx.author).display_avatar.url))

    @client.command(name="botinfo")
    async def botinfo(ctx):
        if ctx.author.id != OWNER_ID: return
        e=discord.Embed(title="Anti-Nuke Utility", color=CYAN)
        e.add_field(name="Security", value="anti-nuke (always on) + betray + mass-mention + lockdown + escalation watch")
        e.add_field(name="Commands", value="antinuke, wl, lockdown, unlockdown, kick, ban, purge, timeout, ping, uptime, serverinfo, userinfo, roleinfo, avatar, botinfo, help")
        await ctx.reply(embed=e)

    @client.command(name="help")
    async def help_cmd(ctx):
        if ctx.author.id != OWNER_ID: return
        e=discord.Embed(title="Commands", color=CYAN)
        e.add_field(name="Security", value="`!antinuke status` `!wl add/remove/list` `!lockdown` `!unlockdown`", inline=False)
        e.add_field(name="Moderation", value="`!kick` `!ban` `!purge` `!timeout`", inline=False)
        e.add_field(name="Utility", value="`!ping` `!uptime` `!serverinfo` `!userinfo` `!roleinfo` `!avatar` `!botinfo`", inline=False)
        await ctx.reply(embed=e)

    return client

async def main():
    load_state()
    print(f"{ANSI_CYAN}[SYSTEM]{ANSI_RESET} {len(BOT_TOKENS)} unit(s)")
    for i,t in enumerate(BOT_TOKENS):
        try: asyncio.create_task(build_client(t).start(t)); print(f"{ANSI_CYAN}[UNIT {i+1}]{ANSI_RESET} STARTED")
        except Exception as e: print(f"[UNIT {i+1} FAIL] {e}")
    await asyncio.Event().wait()

if __name__ == "__main__":
    try: asyncio.run(main())
    except Exception as e: print(f"[FATAL] {e}"); traceback.print_exc()
'''

LOGS=[]; BOT_THREAD=None; BOT_PROCESS=None; _LOCK=threading.Lock(); TOKENS={}
TOKEN_RE=re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}$")

def log(m):
    LOGS.append(f"[{time.strftime('%H:%M:%S')}] {m}")
    if len(LOGS)>500: LOGS.pop(0)

def keep_alive():
    u=os.environ.get("RENDER_EXTERNAL_URL")
    if not u: return
    while True:
        time.sleep(300)
        try: requests.get(u, timeout=15)
        except Exception: pass
if not any(t.name=="KA" for t in threading.enumerate()):
    threading.Thread(target=keep_alive, name="KA", daemon=True).start()

def run_bot(single, multi, owner):
    global BOT_PROCESS; TOKENS.clear()
    tl=[single] if single else []
    if multi: tl += [t.strip() for t in re.split(r"[,\n]+", multi) if t.strip()]
    tl=list(dict.fromkeys(tl)); valid=[t for t in tl if TOKEN_RE.match(t)]
    if not valid: log("no valid tokens"); return
    try: oi=int(owner)
    except ValueError: log("owner must be int"); return
    code=BOT_SCRIPT.replace("__TOKENS_LIST__", json.dumps(valid)).replace("__OWNER_ID__", json.dumps(oi))
    fp=os.path.join(os.getcwd(),"antinuke_bot.py"); open(fp,"w",encoding="utf-8").write(code)
    log(f"written {len(valid)} token(s)")
    BOT_PROCESS=subprocess.Popen([sys.executable,"-u",fp],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    for line in iter(BOT_PROCESS.stdout.readline,""):
        log(line.strip())
        if BOT_PROCESS.poll() is not None: break
    BOT_PROCESS.wait(); log(f"exit {BOT_PROCESS.returncode}"); BOT_PROCESS=None

@app.route('/')
def home(): return open("index.html","r",encoding="utf-8").read()

@app.route('/api/start', methods=['POST'])
def start():
    global BOT_THREAD
    with _LOCK:
        if BOT_THREAD and BOT_THREAD.is_alive(): return jsonify({"error":"running"}),400
        d=request.json or {}; t=d.get("token","").strip(); mt=d.get("multi_tokens","").strip(); o=d.get("owner_id","").strip()
        if not t and not mt: return jsonify({"error":"missing token"}),400
        if not o: return jsonify({"error":"missing owner"}),400
        try: int(o)
        except ValueError: return jsonify({"error":"owner must be int"}),400
        LOGS.clear(); log("preparing")
        BOT_THREAD=threading.Thread(target=run_bot,args=(t,mt,o),daemon=True); BOT_THREAD.start()
    return jsonify({"status":"ok"})

@app.route('/api/stop', methods=['POST'])
def stop():
    global BOT_THREAD, BOT_PROCESS
    with _LOCK:
        if BOT_PROCESS and BOT_PROCESS.poll() is None:
            BOT_PROCESS.terminate()
            try: BOT_PROCESS.wait(timeout=15)
            except subprocess.TimeoutExpired: BOT_PROCESS.kill()
        BOT_PROCESS=None; BOT_THREAD=None; TOKENS.clear()
    return jsonify({"status":"ok"})

@app.route('/api/logs')
def logs(): return jsonify({"logs":LOGS,"tokens":TOKENS})

if __name__=='__main__': app.run(host='0.0.0.0', port=int(os.environ.get("PORT",5000)))