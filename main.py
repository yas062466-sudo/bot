import os, sqlite3, time, io
from collections import defaultdict, deque
import discord
from discord.ext import commands
from discord import app_commands
os.makedirs(os.getenv('DATA_DIR','data'),exist_ok=True)
db=sqlite3.connect(os.path.join(os.getenv('DATA_DIR','data'),'esports.db'))
db.execute('PRAGMA journal_mode=WAL'); db.execute('PRAGMA busy_timeout=5000')
db.executescript('CREATE TABLE IF NOT EXISTS config(g INTEGER,k TEXT,v TEXT,PRIMARY KEY(g,k)); CREATE TABLE IF NOT EXISTS xp(g INTEGER,u INTEGER,n INTEGER,PRIMARY KEY(g,u)); CREATE TABLE IF NOT EXISTS roster(g INTEGER,u INTEGER,role TEXT,PRIMARY KEY(g,u));')
def get(g,k,d='0'):
 r=db.execute('SELECT v FROM config WHERE g=? AND k=?',(g,k)).fetchone(); return r[0] if r else d
def put(g,k,v):
 db.execute('INSERT OR REPLACE INTO config VALUES(?,?,?)',(g,k,str(v))); db.commit()
def embed(title,body):
 return discord.Embed(title=str(title)[:256],description=str(body)[:4096],color=0x242428).set_footer(text='MobulaRGN • Community Operations')
intents=discord.Intents.default(); intents.members=True; intents.message_content=True; intents.moderation=True
bot=commands.Bot(command_prefix=commands.when_mentioned_or('.', '!'),intents=intents,allowed_mentions=discord.AllowedMentions.none(),help_command=None)
async def log(g,title,body):
 # Send an operations log only when the configured private channel is usable.
 try:
  c=g.get_channel(int(get(g.id,'logs')))
  if not isinstance(c,discord.TextChannel): return False
  # A log channel should remain private to @everyone, and the bot must be able to post.
  if c.permissions_for(g.default_role).view_channel: return False
  perms=c.permissions_for(g.me) if g.me else None
  if not perms or not perms.view_channel or not perms.send_messages or not perms.embed_links: return False
  await c.send(embed=embed(title,body),allowed_mentions=discord.AllowedMentions.none())
  return True
 except (discord.Forbidden,discord.NotFound):
  logger.warning('MobulaRGN could not access the configured log channel in guild %s',g.id)
  return False
 except discord.HTTPException:
  logger.exception('MobulaRGN log delivery failed in guild %s',g.id)
  return False
MANAGER_ID = int(os.getenv('MANAGER_ID', '1287071899737919549'))
TARGET_GUILD_ID = int(os.getenv('TARGET_GUILD_ID', '1576487675051909161'))
# MobulaRGN rebrand migration. Preserve existing IDs and user settings except the old branded banner.
if get(TARGET_GUILD_ID,'mobulargn_rebrand_v1','0') != '1':
 put(TARGET_GUILD_ID,'brand','MobulaRGN')
 old_banner=get(TARGET_GUILD_ID,'welcome_banner','')
 if 'CURRENTESP_HEADER' in old_banner.upper():
  put(TARGET_GUILD_ID,'welcome_banner','')
 put(TARGET_GUILD_ID,'mobulargn_rebrand_v1','1')

# Apply requested welcome configuration once, preserving later manual edits.
if get(TARGET_GUILD_ID,'welcome_config_dec13','0') != '1':
 for key,value in {'welcome_banner': '', 'welcome_rules': '1576487675513405503', 'welcome_applications': '1576487675513405504', 'welcome_tickets': '1576501381131538528'}.items():
  put(TARGET_GUILD_ID,key,value)
 put(TARGET_GUILD_ID,'welcome_config_dec13','1')
# Apply the requested link correction to existing Railway databases once.
if get(TARGET_GUILD_ID,'welcome_links_swap_v1','0') != '1':
 put(TARGET_GUILD_ID,'welcome_applications','1576487675513405504')
 put(TARGET_GUILD_ID,'welcome_tickets','1576501381131538528')
 put(TARGET_GUILD_ID,'welcome_links_swap_v1','1')


def manager(g, user):
 return bool(g and user.id in (g.owner_id, MANAGER_ID))

def app_access(**perms):
 async def predicate(i):
  if manager(i.guild,i.user): return True
  missing=[k for k,v in perms.items() if getattr(i.permissions,k,None)!=v]
  if missing: raise app_commands.MissingPermissions(missing)
  return True
 return app_commands.check(predicate)

def prefix_access(**perms):
 async def predicate(ctx):
  if manager(ctx.guild,ctx.author): return True
  missing=[k for k,v in perms.items() if getattr(ctx.permissions,k,None)!=v]
  if missing: raise commands.MissingPermissions(missing)
  return True
 return commands.check(predicate)

async def owner(i):
 if manager(i.guild,i.user): return True
 await i.response.send_message('Server owner or designated bot manager only.',ephemeral=True); return False
# Persistent, independent ticket sequences. Ignore legacy Discord snowflake names.
db.execute('CREATE TABLE IF NOT EXISTS ticket_counters(g INTEGER,kind TEXT,n INTEGER NOT NULL,PRIMARY KEY(g,kind))'); db.commit()
def next_ticket_number(g,kind,channel_names):
 prefix=kind+'-'
 existing=[int(name[len(prefix):]) for name in channel_names if name.startswith(prefix) and name[len(prefix):].isascii() and name[len(prefix):].isdigit() and len(name[len(prefix):])<=12]
 with db:
  db.execute('INSERT OR IGNORE INTO ticket_counters VALUES(?,?,?)',(g,kind,max(existing,default=0)))
  db.execute('UPDATE ticket_counters SET n=MAX(n,?)+1 WHERE g=? AND kind=?',(max(existing,default=0),g,kind))
  return db.execute('SELECT n FROM ticket_counters WHERE g=? AND kind=?',(g,kind)).fetchone()[0]

class Ticket(discord.ui.View):
 def __init__(self): super().__init__(timeout=None)
 @discord.ui.button(label='Support',style=discord.ButtonStyle.secondary,custom_id='esports:support')
 async def support(self,i,b): await self.open(i,'support')
 @discord.ui.button(label='Team application',style=discord.ButtonStyle.danger,custom_id='esports:apply')
 async def apply(self,i,b): await self.open(i,'application')
 @discord.ui.button(label='Scrim request',style=discord.ButtonStyle.primary,custom_id='esports:scrim')
 async def scrim(self,i,b): await self.open(i,'scrim')
 async def open(self,i,kind,details=None):
  await i.response.defer(ephemeral=True)
  async with ticket_locks[(i.guild.id,i.user.id)]:
   await self.create_ticket(i,kind,details)
 async def create_ticket(self,i,kind,details=None):
  g=i.guild; cat=g.get_channel(int(get(g.id,'category_'+kind,get(g.id,'category')))); cat=cat if isinstance(cat,discord.CategoryChannel) else g.get_channel(int(get(g.id,'category'))); staff=g.get_role(int(get(g.id,'staff')))
  if g.id != TARGET_GUILD_ID: return await i.followup.send('MobulaRGN is configured for another server.',ephemeral=True)
  if not isinstance(cat,discord.CategoryChannel) or not staff or staff.is_default(): return await i.followup.send('Ticket category or staff role is missing. Ask a manager to run .setup and Save setup.',ephemeral=True)
  if not all(getattr(cat.permissions_for(g.me),p) for p in ('view_channel','manage_channels','manage_roles')): return await i.followup.send('MobulaRGN lacks ticket category permissions. Ask a manager to run .diagnose.',ephemeral=True)
  existing=next((c for c in g.text_channels if c.topic==f'esports:{i.user.id}'),None)
  if existing: return await i.followup.send(f'You already have a ticket: {existing.mention}',ephemeral=True)
  number=next_ticket_number(g.id,kind,[ch.name for ch in g.text_channels])
  c=await g.create_text_channel(f'{kind}-{number}',category=cat,topic=f'esports:{i.user.id}',overwrites={g.default_role:discord.PermissionOverwrite(view_channel=False),i.user:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),staff:discord.PermissionOverwrite(view_channel=True,send_messages=True,read_message_history=True),g.me:discord.PermissionOverwrite(view_channel=True,send_messages=True,manage_channels=True,read_message_history=True)})
  with db:
   db.execute('INSERT OR IGNORE INTO ticket_meta VALUES(?,?,?,?,?,?)',(g.id,c.id,i.user.id,kind,'Normal',time.time()))
  # Send a single notification to the configured staff role only.
  if staff.mentionable or c.permissions_for(g.me).mention_everyone:
   try:
    await c.send(f'{staff.mention} — a new ticket has been opened.',allowed_mentions=discord.AllowedMentions(everyone=False,users=False,roles=[staff],replied_user=False))
   except discord.HTTPException:
    logger.exception('Staff notification failed for ticket %s',c.id)
  else:
   await c.send('Staff notification unavailable: allow the bot to mention the configured staff role.',allowed_mentions=discord.AllowedMentions.none())
  await c.send(view=card(txt(f'## {kind.title()} Ticket\nWelcome {i.user.mention}. Our team will review your request as soon as possible.'),sep(),txt('**Next steps**\nTell us about your application or inquiry. Please wait for a staff member.'),TicketControls.row()),allowed_mentions=discord.AllowedMentions.none()); await i.followup.send(f'Opened {c.mention}',ephemeral=True)
  if details: await c.send(embed=embed('Ticket intake',details),allowed_mentions=discord.AllowedMentions.none())
  await security_notice(g,'TICKET OPENED',f'Channel: {c.id} | Member: {i.user.id} | Type: {kind}')
@bot.event
async def setup_hook():
 bot.add_view(VerifyPanel()); bot.add_view(Ticket()); bot.add_view(ApplicationPanel()); bot.add_view(help_panel(None)); bot.add_view(TicketControls())
 try:
  logger.info('Guild-only command sync configured for %s', TARGET_GUILD_ID)
 except discord.HTTPException: logger.exception('Global sync failed; guild sync will still run')
@bot.tree.command(description='Open the interactive server setup panel')
async def setup(i:discord.Interaction):
 if not await owner(i): return
 await i.response.send_message('**MobulaRGN Setup**\nSelect a ticket category, staff role and private logs channel, then press Save.',view=SetupView(i.guild,i.user.id),ephemeral=True)
@bot.tree.command(description='Publish the esports ticket panel')
async def panel(i:discord.Interaction):
 if not await owner(i): return
 await i.response.send_message(view=ApplicationPanel(i.guild))
@bot.tree.command(description='Close a ticket and save a transcript to private logs')
async def close(i:discord.Interaction,reason:str='Resolved'):
 if not ticket_authorized(i): return await i.response.send_message('Not authorized.',ephemeral=True)
 await i.response.send_message('Close this ticket? A transcript will be saved to private logs before deletion.',view=CloseConfirm(i.user.id,reason),ephemeral=True)
async def send_welcome(m, channel, preview=False):
 g=m.guild
 message=get(g.id,'welcome_message','Thank you for joining **MobulaRGN**.\n\nWe are glad to have you as part of our community.')
 message=message.replace('{user}',m.mention).replace('{server}',g.name).replace('{count}',str(g.member_count or len(g.members)))
 e=discord.Embed(title='Welcome to MobulaRGN',description=f'Hey, {m.mention}!\n\n{message}'[:4096],color=0x242428,timestamp=discord.utils.utcnow())
 e.set_thumbnail(url=m.display_avatar.url)
 e.add_field(name='MEMBER COUNT',value=f'**{g.member_count or len(g.members):,}**',inline=False)
 links=[]
 for key,label in [('welcome_rules','Rules'),('welcome_applications','Requirements'),('welcome_tickets','Support')]:
  dest=g.get_channel(int(get(g.id,key,'0')))
  if dest and dest.permissions_for(m).view_channel: links.append((label,dest))
 if links: e.add_field(name='GETTING STARTED',value='\n'.join(f'**{label}** — {dest.mention}' for label,dest in links),inline=False)
 banner=get(g.id,'welcome_banner','')
 if banner: e.set_image(url=banner)
 e.set_footer(text='MobulaRGN™ • Welcome to the community')
 view=discord.ui.View() if links else None
 for label,dest in links:
  view.add_item(discord.ui.Button(label=label,url=f'https://discord.com/channels/{g.id}/{dest.id}'))
 ping=not preview and get(g.id,'welcome_ping','1')=='1'
 kwargs={'view':view} if view else {}
 await channel.send(content=m.mention if ping else None,embed=e,allowed_mentions=discord.AllowedMentions(users=[m] if ping else [],roles=False,everyone=False,replied_user=False),**kwargs)

@bot.event
async def on_member_join(m):
 if m.guild.id != TARGET_GUILD_ID or m.bot: return
 c=m.guild.get_channel(int(get(m.guild.id,'welcome')))
 if isinstance(c,discord.TextChannel):
  try: await send_welcome(m,c)
  except discord.HTTPException: logger.exception('Welcome delivery failed in %s',c.id)

@bot.tree.command(description='Toggle basic spam protection')
async def automod(i:discord.Interaction,enabled:bool):
 if not await owner(i): return
 put(i.guild.id,'automod',int(enabled)); await i.response.send_message(f'Automod: {enabled}',ephemeral=True)
recent=defaultdict(deque); last={}
@bot.event
async def on_message(m):
 if not m.guild or m.guild.id != TARGET_GUILD_ID or m.author.bot: return
 key=(m.guild.id,m.author.id); now=time.monotonic()
 if get(m.guild.id,'automod')=='1' and not m.author.guild_permissions.manage_messages:
  q=recent[key]; q.append(now)
  while q and now-q[0]>5: q.popleft()
  if len(q)>5 or len(m.mentions)>5 or len(m.role_mentions)>3 or m.mention_everyone or 'discord.gg/' in m.content.lower() or 'discord.com/invite/' in m.content.lower():
   try: await m.delete(); await log(m.guild,'Automod',f'Message removed from {m.author.id}')
   except discord.Forbidden: pass
   return
 if now-last.get(key,-100)>60:
  last[key]=now; db.execute('INSERT INTO xp VALUES(?,?,10) ON CONFLICT(g,u) DO UPDATE SET n=n+10',key); db.commit()
 await bot.process_commands(m)
@bot.tree.command(description='View your activity rank')
async def rank(i:discord.Interaction):
 r=db.execute('SELECT n FROM xp WHERE g=? AND u=?',(i.guild.id,i.user.id)).fetchone(); await i.response.send_message(embed=embed('PLAYER RANK',f'{r[0] if r else 0} XP'))
@bot.tree.command(description='View activity leaderboard')
async def leaderboard(i:discord.Interaction):
 rows=db.execute('SELECT u,n FROM xp WHERE g=? ORDER BY n DESC LIMIT 10',(i.guild.id,)).fetchall(); await i.response.send_message(embed=embed('LEADERBOARD','\n'.join(f'{j+1}. <@{u}> — {n} XP' for j,(u,n) in enumerate(rows)) or 'No entries yet.'),allowed_mentions=discord.AllowedMentions.none())
@bot.tree.command(description='Add or update a roster player')
@app_access(manage_guild=True)
async def roster_add(i:discord.Interaction,player:discord.Member,position:str):
 db.execute('INSERT OR REPLACE INTO roster VALUES(?,?,?)',(i.guild.id,player.id,position)); db.commit(); await i.response.send_message('Roster updated.',ephemeral=True)
@bot.tree.command(description='Display competitive roster')
async def roster(i:discord.Interaction):
 rows=db.execute('SELECT u,role FROM roster WHERE g=? LIMIT 30',(i.guild.id,)).fetchall(); await i.response.send_message(embed=embed('COMPETITIVE ROSTER','\n'.join(f'<@{u}> — {r}' for u,r in rows)[:4000] or 'No players yet.'),allowed_mentions=discord.AllowedMentions.none())
@bot.tree.command(description='Announce a scrim or tournament')
@app_access(manage_guild=True)
async def event(i:discord.Interaction,title:str,details:str):
 await i.response.send_message(embed=embed(title,details),allowed_mentions=discord.AllowedMentions.none())
@bot.tree.command(description='Kick a member')
@app_access(kick_members=True)
async def kick(i:discord.Interaction,member:discord.Member,reason:str='No reason provided'):
 if member.id==i.guild.owner_id or (i.user.id!=i.guild.owner_id and member.top_role>=i.user.top_role) or member.top_role>=i.guild.me.top_role: return await i.response.send_message('Role hierarchy prevents this.',ephemeral=True)
 await member.kick(reason=reason); await i.response.send_message('Member kicked.',ephemeral=True); await log(i.guild,'Kick',f'{member.id}: {reason}')
@bot.tree.error
async def error(i,e):
 logger.error('Command failed: %r',e,exc_info=(type(e),e,e.__traceback__))
 msg='Command failed. Check permissions and configuration.'
 if isinstance(e,app_commands.CommandNotFound): msg='This slash command is outdated. Ask the server owner to run .sync here, then reopen Discord.'
 elif isinstance(e,app_commands.TransformerError): msg='Choose an existing channel or role from the command picker in this server.'
 if i.response.is_done(): await i.followup.send(msg,ephemeral=True)
 else: await i.response.send_message(msg,ephemeral=True)

# Security engine: audit-log based, owner-controlled, persistent incident history.
import asyncio
from discord.ext import tasks
import logging
logger=logging.getLogger('esports.security')
db.executescript('CREATE TABLE IF NOT EXISTS trusted(g INTEGER,u INTEGER,PRIMARY KEY(g,u)); CREATE TABLE IF NOT EXISTS incidents(g INTEGER,e INTEGER PRIMARY KEY,u INTEGER,action TEXT,ts REAL,result TEXT);')
security_group=app_commands.Group(name='security',description='Advanced server protection',guild_only=True)
bot.tree.add_command(security_group)
locks=defaultdict(asyncio.Lock)
windows=defaultdict(deque)
# Role assignment events intentionally excluded; role creation/deletion and edits monitored.
WATCH={'channel_delete','channel_create','role_delete','role_create','role_update','ban','kick','webhook_create','webhook_delete','webhook_update','bot_add','guild_update','channel_update','overwrite_create','overwrite_update','overwrite_delete','prune'}
LIMITS={1:8,2:5,3:3,4:3}
SECURITY_WINDOW=20
AUDIT_LOOKBACK=90
db.execute("CREATE INDEX IF NOT EXISTS incidents_actor_time ON incidents(g,u,ts)"); db.commit()
DANGEROUS_MASK=discord.Permissions(administrator=True,manage_guild=True,manage_roles=True,manage_channels=True,ban_members=True,kick_members=True,manage_webhooks=True).value
async def trusted(g,u):
 return u in (g.owner_id,MANAGER_ID,bot.user.id) or db.execute('SELECT 1 FROM trusted WHERE g=? AND u=?',(g.id,u)).fetchone() is not None
async def security_notice(g,title,body):
 try: await log(g,title,body)
 except discord.HTTPException: logger.warning('Cannot send security log for %s',g.id)
 finally: logger.info('Security notice guild=%s title=%s',g.id,title)
async def contain(g,u):
 try:
  m=g.get_member(u) or await g.fetch_member(u)
  if m.id==g.owner_id or m.top_role>=g.me.top_role: return 'Blocked by role hierarchy'
  dangerous=('administrator','manage_guild','manage_channels','manage_roles','ban_members','kick_members','manage_webhooks','manage_messages','mention_everyone')
  roles=[r for r in m.roles if not r.is_default() and any(getattr(r.permissions,p) for p in dangerous)]
  removable=[r for r in roles if not r.managed and r<g.me.top_role]
  if removable:
   db.execute('INSERT INTO containment(g,u,roles,ts) VALUES(?,?,?,?)',(g.id,u,json.dumps([r.id for r in removable]),time.time())); db.commit()
   await m.remove_roles(*removable,reason='Anti-nuke: emergency permission containment',atomic=True)
  m=await g.fetch_member(u)
  residual=any(getattr(m.guild_permissions,p) for p in dangerous)
  return f'Removed {len(removable)} privileged roles; '+('dangerous permissions remain; owner intervention required' if residual else 'privileged permissions contained')
 except discord.HTTPException as e: return f'Containment failed: HTTP {e.status}'
async def kick_security_actor(g,u):
 try:
  if await trusted(g,u): return 'Skipped: trusted actor'
  me=g.me
  if not me or not me.guild_permissions.kick_members: return 'Kick blocked: missing Kick Members permission'
  m=await g.fetch_member(u)
  if m.id==g.owner_id or m.id==me.id or m.top_role>=me.top_role: return 'Kick blocked: protected member or role hierarchy'
  if await trusted(g,u): return 'Skipped: trusted actor'
  await m.kick(reason='MobulaRGN anti-nuke: configured audit-event threshold reached')
  return 'Kicked from server'
 except discord.NotFound: return 'Actor no longer in server'
 except discord.HTTPException as e: return f'Kick failed: HTTP {e.status}'

@bot.event
async def on_audit_log_entry_create(entry):
 g=entry.guild; u=entry.user_id; action=entry.action.name
 if g.id != TARGET_GUILD_ID: return
 if time.time()-entry.created_at.timestamp()>90: return
 if not u or action not in WATCH or get(g.id,'security_level')=='0' or await trusted(g,u): return
 # Ordinary cosmetic role/channel edits are not counted.
 if action=='role_update':
  before=getattr(entry.before,'permissions',None); after=getattr(entry.after,'permissions',None)
  if before is None or after is None or not (after.value & ~before.value & DANGEROUS_MASK): return
 if action=='channel_update' and getattr(entry.before,'overwrites',None)==getattr(entry.after,'overwrites',None): return
 async with locks[g.id]:
  if db.execute('SELECT 1 FROM incidents WHERE e=?',(entry.id,)).fetchone(): return
  now=time.time(); event_time=entry.created_at.timestamp()
  if get(g.id,'security_level')=='0' or await trusted(g,u): return
  level=int(get(g.id,'security_level')); threshold=LIMITS.get(level,5)
  if level==4 and action in ('overwrite_create','overwrite_update','overwrite_delete'):
   before=getattr(entry.before,'allow',None); after=getattr(entry.after,'allow',None)
   old_deny=getattr(entry.before,'deny',None); new_deny=getattr(entry.after,'deny',None)
   added=getattr(after,'value',0) & ~getattr(before,'value',0)
   removed=getattr(old_deny,'value',0) & ~getattr(new_deny,'value',0)
   if not ((added|removed)&DANGEROUS_MASK): return
  if level==4 and action=='channel_update': return
  # Persist actual event times so a restart does not erase the detection window.
  with db:
   db.execute('INSERT INTO incidents VALUES(?,?,?,?,?,?)',(g.id,entry.id,u,action,event_time,'Observed'))
  rows=db.execute("SELECT ts,result,action FROM incidents WHERE g=? AND u=? AND ts>=? AND ts<=?",(g.id,u,now-SECURITY_WINDOW,now+5)).fetchall()
  permission_actions={'role_update','overwrite_create','overwrite_update','overwrite_delete','channel_update'}
  if level==4:
   if action=='channel_delete': threshold=1; relevant={'channel_delete'}
   elif action in permission_actions: threshold=2; relevant=permission_actions
   elif action in ('ban','kick'): threshold=3; relevant={'ban','kick'}
   else: relevant={action}
  else: relevant=WATCH
  count=sum(1 for _,result,a in rows if result=='Observed' and a in relevant)
  if count>=threshold and now-event_time<=SECURITY_WINDOW:
   result='Threshold reached (monitor only)'
   if get(g.id,'security_mode','monitor')=='contain':
    result=await contain(g,u)
   elif get(g.id,'security_mode','monitor')=='kick':
    result=await kick_security_actor(g,u)
   with db:
    db.execute("UPDATE incidents SET result='Grouped into incident' WHERE g=? AND u=? AND ts>=? AND result='Observed' AND action IN ("+",".join("?" for _ in relevant)+")",(g.id,u,now-SECURITY_WINDOW,*sorted(relevant)))
    db.execute('UPDATE incidents SET result=? WHERE e=?',(result,entry.id))
   logger.warning('Security incident guild=%s actor=%s action=%s count=%s result=%s',g.id,u,action,count,result)
   await security_notice(g,'SECURITY | INCIDENT',f'Actor ID: {u}\nAction: {action}\nLevel: {level}\nEvents: {count}\nResult: {result}')

@security_group.command(name='configure',description='Set protection level and response mode')
@app_commands.choices(mode=[app_commands.Choice(name='Monitor only',value='monitor'),app_commands.Choice(name='Remove dangerous roles',value='contain'),app_commands.Choice(name='Kick offending member',value='kick')])
async def security_config(i:discord.Interaction,level:app_commands.Range[int,0,4],mode:str='monitor'):
 if not await owner(i): return
 async with locks[i.guild.id]:
  put(i.guild.id,'security_level',level); put(i.guild.id,'security_mode',mode)
  with db: db.execute("UPDATE incidents SET result='Previous configuration' WHERE g=? AND result='Observed'",(i.guild.id,))
  for key in list(windows):
   if key[0]==i.guild.id: windows.pop(key,None)
 await i.response.send_message(embed=embed('SECURITY CONFIGURATION',f'Level: {level}\nMode: {mode}\nWindow: 20 seconds\nThreshold: {LIMITS.get(level,"Disabled")} (Level 4: 3 bans/kicks combined, 2 permission changes, 1 channel deletion)'),ephemeral=True)
@security_group.command(name='trust',description='Add or remove a trusted administrator')
async def security_trust(i:discord.Interaction,member:discord.Member,enabled:bool):
 if not await owner(i): return
 if enabled: db.execute('INSERT OR IGNORE INTO trusted VALUES(?,?)',(i.guild.id,member.id))
 else: db.execute('DELETE FROM trusted WHERE g=? AND u=?',(i.guild.id,member.id))
 db.commit(); await i.response.send_message('Trusted list updated.',ephemeral=True)
@security_group.command(name='status',description='Check protection and bot permissions')
async def security_status(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild; p=g.me.guild_permissions
 checks='\n'.join(f'{name}: {"OK" if getattr(p,name) else "MISSING"}' for name in ('view_audit_log','manage_roles','manage_channels','manage_messages','kick_members'))
 await i.response.send_message(embed=embed('SECURITY | STATUS',f'Level: {get(g.id,"security_level")}\nMode: {get(g.id,"security_mode","monitor")}\n{checks}\nBot role: {g.me.top_role.name}'),ephemeral=True)
@security_group.command(name='readiness',description='Check anti-nuke hierarchy and private alert delivery')
async def security_readiness(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild; me=g.me
 if not me: return await i.response.send_message('Bot member unavailable.',ephemeral=True)
 c=g.get_channel(int(get(g.id,'logs')))
 blocked=[r.name for r in g.roles if not r.is_default() and r.permissions.value & DANGEROUS_MASK and (r.managed or r>=me.top_role)]
 lines=[f'Audit log: {me.guild_permissions.view_audit_log}',f'Manage roles: {me.guild_permissions.manage_roles}',f'Kick members: {me.guild_permissions.kick_members}',f'Private alerts: {bool(c and not c.permissions_for(g.default_role).view_channel and c.permissions_for(me).send_messages and c.permissions_for(me).embed_links)}',f'Protection level: {get(g.id,"security_level")}',f'Unmanageable privileged roles: {", ".join(blocked) or "None"}']
 await i.response.send_message(embed=embed('MOBULARGN | SECURITY READINESS','\n'.join(lines)),ephemeral=True)

@security_group.command(name='incidents',description='View recent audit security events')
async def security_incidents(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT u,action,ts,result FROM incidents WHERE g=? ORDER BY ts DESC LIMIT 10',(i.guild.id,)).fetchall()
 await i.response.send_message(embed=embed('SECURITY | HISTORY','\n'.join(f'<t:{int(t)}:R> | {u} | {a} | {r}' for u,a,t,r in rows)[:4000] or 'No events recorded.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
@security_group.command(name='trusted',description='View trusted administrators')
async def security_trusted(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT u FROM trusted WHERE g=?',(i.guild.id,)).fetchall()
 await i.response.send_message(embed=embed('TRUSTED ADMINISTRATORS','\n'.join(str(r[0]) for r in rows)[:3900] or 'No additional trusted users.'),ephemeral=True)
presence_lock = asyncio.Lock()
last_presence = None

async def apply_current_presence(mode, text, state):
 global last_presence
 if mode == 'tickets':
  g = bot.get_guild(TARGET_GUILD_ID)
  count = sum(1 for c in g.text_channels if (c.topic or '').startswith('esports:')) if g else 0
  text = f'{count} open tickets | /security'
  activity = discord.Activity(type=discord.ActivityType.watching, name=text)
 elif mode == 'clear':
  activity = None
 elif mode == 'playing':
  activity = discord.Game(name=text)
 else:
  activity = discord.Activity(type=getattr(discord.ActivityType, mode), name=text)
 key = (mode, text, state)
 if key != last_presence:
  await bot.change_presence(activity=activity, status=getattr(discord.Status, state))
  last_presence = key

@tasks.loop(minutes=2)
async def ticket_presence():
 async with presence_lock:
  try:
   await apply_current_presence(get(TARGET_GUILD_ID,'presence_mode','tickets'), get(TARGET_GUILD_ID,'presence_text',''), get(TARGET_GUILD_ID,'presence_state','online'))
  except discord.HTTPException:
   logger.exception('Presence refresh failed')

@bot.event
async def on_ready():
 global last_presence
 last_presence = None
 if not getattr(bot,"guild_sync_complete",False):
  for guild in bot.guilds:
   if guild.id != TARGET_GUILD_ID: continue
   try:
    await sync_guild(guild)
    bot.guild_sync_complete=True
   except discord.HTTPException: logger.exception("Guild sync failed for %s",guild.id)
 if not ticket_presence.is_running(): ticket_presence.start()
 else: await ticket_presence()
 logger.info('MobulaRGN online as %s',bot.user)
 if not maintenance.is_running(): maintenance.start()
 if not snapshots.is_running(): snapshots.start()
 if not audit_reconcile.is_running(): audit_reconcile.start()
 if not chat_revival.is_running(): chat_revival.start()
@bot.tree.command(description='Show esports bot commands')
async def help(i:discord.Interaction):
 await i.response.send_message(view=help_panel(i.guild),ephemeral=True)
bot.setup_hook = setup_hook
for command in bot.tree.get_commands():
 command.guild_only = True


# V3: persistent warnings, ticket ownership and read-only recovery snapshots.
import json
import datetime
import traceback

db.executescript('CREATE TABLE IF NOT EXISTS warnings(id INTEGER PRIMARY KEY AUTOINCREMENT,g INTEGER,u INTEGER,staff INTEGER,reason TEXT,ts REAL); CREATE TABLE IF NOT EXISTS claims(g INTEGER,c INTEGER,u INTEGER,PRIMARY KEY(g,c));')

def staff_access(i):
 return manager(i.guild,i.user) or any(r.id==int(get(i.guild.id,'staff')) for r in i.user.roles)

def can_moderate(i,m):
 return m.id not in (i.guild.owner_id,i.user.id,bot.user.id) and (manager(i.guild,i.user) or i.user.top_role>m.top_role) and i.guild.me.top_role>m.top_role

@bot.tree.command(description='Record a persistent member warning')
@app_access(moderate_members=True)
async def warn(i:discord.Interaction,member:discord.Member,reason:str):
 if not can_moderate(i,member): return await i.response.send_message('Role hierarchy prevents this.',ephemeral=True)
 cur=db.execute('INSERT INTO warnings(g,u,staff,reason,ts) VALUES(?,?,?,?,?)',(i.guild.id,member.id,i.user.id,reason[:1000],time.time())); db.commit()
 await i.response.send_message(embed=embed('WARNING RECORDED',f'Case #{cur.lastrowid} • {member.display_name}'),ephemeral=True)
 await security_notice(i.guild,'Moderation warning',f'Case #{cur.lastrowid} | {member.id} | {reason[:1000]}')

@bot.tree.command(description='Review member warnings')
@app_access(moderate_members=True)
async def warnings(i:discord.Interaction,member:discord.Member):
 rows=db.execute('SELECT id,reason,ts FROM warnings WHERE g=? AND u=? ORDER BY id DESC LIMIT 10',(i.guild.id,member.id)).fetchall()
 await i.response.send_message(embed=embed('WARNING HISTORY','\n'.join(f'#{n} • <t:{int(t)}:d> • {r[:250]}' for n,r,t in rows) or 'No warnings.'),ephemeral=True)

@bot.tree.command(description='Remove a warning by case number')
@app_access(moderate_members=True)
async def unwarn(i:discord.Interaction,case:int):
 cur=db.execute('DELETE FROM warnings WHERE g=? AND id=?',(i.guild.id,case)); db.commit()
 await i.response.send_message('Warning removed.' if cur.rowcount else 'Case not found.',ephemeral=True)

@bot.tree.command(description='Temporarily timeout a member')
@app_access(moderate_members=True)
async def timeout(i:discord.Interaction,member:discord.Member,minutes:app_commands.Range[int,1,1440],reason:str='Moderation'):
 if not can_moderate(i,member) or member.guild_permissions.administrator: return await i.response.send_message('Cannot moderate this member.',ephemeral=True)
 await member.timeout(datetime.timedelta(minutes=minutes),reason=reason[:400]); await i.response.send_message('Timeout applied.',ephemeral=True)
 await security_notice(i.guild,'Timeout',f'{member.id} | {minutes} minutes | {reason[:400]}')

@bot.tree.command(description='Claim this support ticket')
async def ticket_claim(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Staff ticket command only.',ephemeral=True)
 cur=db.execute('INSERT OR IGNORE INTO claims VALUES(?,?,?)',(i.guild.id,i.channel.id,i.user.id)); db.commit()
 await i.response.send_message(embed=embed('TICKET CLAIM',f'Assigned to {i.user.display_name}' if cur.rowcount else 'Already claimed.'))

@bot.tree.command(description='Remove a player from the competitive roster')
@app_access(manage_guild=True)
async def roster_remove(i:discord.Interaction,player:discord.Member):
 db.execute('DELETE FROM roster WHERE g=? AND u=?',(i.guild.id,player.id)); db.commit(); await i.response.send_message('Roster updated.',ephemeral=True)

@bot.tree.command(description='Publish an esports tryout announcement')
@app_access(manage_guild=True)
async def tryout(i:discord.Interaction,game:str,date:str,requirements:str):
 await i.response.send_message(embed=embed('COMPETITIVE TRYOUTS',f'**Game:** {game[:100]}\n**When:** {date[:100]}\n**Requirements:** {requirements[:1500]}\nOpen a team application ticket to apply.'))

@security_group.command(name='backup',description='Export server roles and channel configuration for recovery')
async def security_backup(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild
 data={'guild':g.id,'created':time.time(),'roles':[{'id':r.id,'name':r.name,'permissions':r.permissions.value,'position':r.position,'managed':r.managed} for r in g.roles],'channels':[{'id':c.id,'name':c.name,'type':str(c.type),'category':c.category_id if hasattr(c,'category_id') else None,'position':c.position,'overwrites':[{'id':t.id,'type':'role' if isinstance(t,discord.Role) else 'member','allow':o.pair()[0].value,'deny':o.pair()[1].value} for t,o in c.overwrites.items()]} for c in g.channels]}
 await i.response.send_message('Private configuration export. Keep it secure; this is not an automatic restore.',file=discord.File(io.BytesIO(json.dumps(data,indent=2).encode()),filename='server-backup.json'),ephemeral=True)

@security_group.command(name='review',description='Review privileged roles and protection gaps')
async def security_review(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild; roles=[r for r in g.roles if r.permissions.value & DANGEROUS_MASK]
 lines=[f'{r.name[:70]} | {len(r.members)} members | '+('not manageable' if r>=g.me.top_role or r.managed or r.is_default() else 'manageable') for r in roles[:35]]
 await i.response.send_message(embed=embed('PRIVILEGE REVIEW','\n'.join(lines)[:3900] or 'No privileged roles found.'),ephemeral=True)

@tasks.loop(minutes=10)
async def maintenance():
 now=time.monotonic()
 for k in list(last):
  if now-last[k]>600: last.pop(k,None)
 for k,q in list(recent.items()):
  if not q or now-q[-1]>60: recent.pop(k,None)
 for k,q in list(windows.items()):
  if not q or time.time()-q[-1]>60: windows.pop(k,None)
 db.execute('DELETE FROM incidents WHERE ts<?',(time.time()-30*86400,)); db.commit()

for command in bot.tree.get_commands(): command.guild_only=True

# V4 operations and recovery
from pathlib import Path
ticket_locks=defaultdict(asyncio.Lock)
db.execute('CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY AUTOINCREMENT,g INTEGER,opponent TEXT,game TEXT,schedule TEXT)')
db.execute('CREATE TABLE IF NOT EXISTS snapshots(g INTEGER PRIMARY KEY,ts REAL,payload TEXT)'); db.commit()

def snapshot(g):
 return {'guild':g.id,'roles':[{'id':r.id,'name':r.name,'permissions':r.permissions.value,'position':r.position} for r in g.roles], 'channels':[{'id':c.id,'name':c.name,'type':str(c.type),'category':getattr(c,'category_id',None),'overwrites':[{'id':t.id,'allow':o.pair()[0].value,'deny':o.pair()[1].value} for t,o in c.overwrites.items()]} for c in g.channels]}

@tasks.loop(minutes=30)
async def snapshots():
 for g in bot.guilds:
  if get(g.id,'auto_snapshot')=='1':
   save_version(g)
   db.execute('INSERT OR REPLACE INTO snapshots VALUES(?,?,?)',(g.id,time.time(),json.dumps(snapshot(g))))
 db.commit()

@security_group.command(name='snapshot',description='Enable or disable automatic configuration snapshots')
async def snapshot_config(i:discord.Interaction,enabled:bool):
 if not await owner(i): return
 put(i.guild.id,'auto_snapshot',int(enabled))
 if enabled:
  db.execute('INSERT OR REPLACE INTO snapshots VALUES(?,?,?)',(i.guild.id,time.time(),json.dumps(snapshot(i.guild)))); db.commit()
 await i.response.send_message(f'Automatic snapshots: {enabled}',ephemeral=True)

@security_group.command(name='snapshot_export',description='Download the latest automatic configuration snapshot')
async def snapshot_export(i:discord.Interaction):
 if not await owner(i): return
 r=db.execute('SELECT ts,payload FROM snapshots WHERE g=?',(i.guild.id,)).fetchone()
 if not r: return await i.response.send_message('No saved snapshot.',ephemeral=True)
 await i.response.send_message(f'Snapshot from <t:{int(r[0])}:F>. Configuration only.',file=discord.File(io.BytesIO(r[1].encode()),filename='snapshot.json'),ephemeral=True)

@security_group.command(name='health',description='Inspect security configuration and permission gaps')
async def health(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild; p=g.me.guild_permissions; c=g.get_channel(int(get(g.id,'logs')))
 checks={'Audit log access':p.view_audit_log,'Manage roles':p.manage_roles,'Private log channel':bool(c and not c.permissions_for(g.default_role).view_channel and c.permissions_for(g.me).send_messages),'Anti-nuke enabled':get(g.id,'security_level')!='0','Automod enabled':get(g.id,'automod')=='1','Automatic snapshots':get(g.id,'auto_snapshot')=='1'}
 await i.response.send_message(embed=embed('SECURITY HEALTH','\n'.join(f'{"OK" if v else "CHECK"} | {k}' for k,v in checks.items())),ephemeral=True)

@bot.tree.command(description='View open and claimed support tickets')
async def ticket_stats(i:discord.Interaction):
 if not staff_access(i): return await i.response.send_message('Staff only.',ephemeral=True)
 ids={c.id for c in i.guild.text_channels if (c.topic or '').startswith('esports:')}
 claimed=sum(c in ids for (c,) in db.execute('SELECT c FROM claims WHERE g=?',(i.guild.id,)))
 await i.response.send_message(embed=embed('SUPPORT OPERATIONS',f'Open: {len(ids)}\nClaimed: {claimed}\nUnassigned: {len(ids)-claimed}'),ephemeral=True)

@bot.tree.command(description='Release your assigned ticket')
async def ticket_release(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Staff ticket command only.',ephemeral=True)
 cur=db.execute('DELETE FROM claims WHERE g=? AND c=? AND u=?',(i.guild.id,i.channel_id,i.user.id)); db.commit()
 await i.response.send_message('Ticket released.' if cur.rowcount else 'No ticket assigned to you here.',ephemeral=True)

@bot.tree.command(description='Schedule a competitive match')
@app_access(manage_guild=True)
async def match_add(i:discord.Interaction,opponent:str,game:str,schedule:str):
 cur=db.execute('INSERT INTO matches(g,opponent,game,schedule) VALUES(?,?,?,?)',(i.guild.id,opponent[:100],game[:100],schedule[:150])); db.commit()
 await i.response.send_message(embed=embed('MATCH SCHEDULED',f'#{cur.lastrowid} | {opponent[:100]}\nGame: {game[:100]}\nWhen: {schedule[:150]}'))

@bot.tree.command(description='Show scheduled competitive matches')
async def matches(i:discord.Interaction):
 rows=db.execute('SELECT id,opponent,game,schedule FROM matches WHERE g=? ORDER BY id DESC LIMIT 10',(i.guild.id,)).fetchall()
 await i.response.send_message(embed=embed('MATCH CENTRE','\n'.join(f'#{n} | {o} | {g} | {s}' for n,o,g,s in rows)[:3900] or 'No matches scheduled.'))

@bot.tree.command(description='Remove a scheduled match')
@app_access(manage_guild=True)
async def match_remove(i:discord.Interaction,match_id:int):
 cur=db.execute('DELETE FROM matches WHERE g=? AND id=?',(i.guild.id,match_id)); db.commit()
 await i.response.send_message('Match removed.' if cur.rowcount else 'Match not found.',ephemeral=True)

for command in bot.tree.get_commands(): command.guild_only=True


# V5: recovery history, audit reconciliation, operations and moderation.
db.executescript("""CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY,g INTEGER,ts REAL,payload TEXT);
CREATE TABLE IF NOT EXISTS containment(id INTEGER PRIMARY KEY,g INTEGER,u INTEGER,roles TEXT,ts REAL);
CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY,g INTEGER,opponent TEXT,ours INTEGER,theirs INTEGER,ts REAL);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY,g INTEGER,c INTEGER,u INTEGER,body TEXT,ts REAL);""")
def save_version(g):
 db.execute('INSERT INTO versions(g,ts,payload) VALUES(?,?,?)',(g.id,time.time(),json.dumps(snapshot(g))))
 db.execute('DELETE FROM versions WHERE g=? AND id NOT IN (SELECT id FROM versions WHERE g=? ORDER BY id DESC LIMIT 48)',(g.id,g.id)); db.commit()

@tasks.loop(seconds=15)
async def audit_reconcile():
 for g in bot.guilds:
  if g.id != TARGET_GUILD_ID or get(g.id,'security_level')=='0' or not g.me or not g.me.guild_permissions.view_audit_log: continue
  try:
   entries=[e async for e in g.audit_logs(limit=150,after=discord.utils.utcnow()-datetime.timedelta(seconds=AUDIT_LOOKBACK))]
   for e in reversed(entries): await on_audit_log_entry_create(e)
  except discord.HTTPException: logger.warning('Audit reconciliation failed for %s',g.id)
  except Exception: logger.exception('Audit reconciliation error for %s',g.id)

@security_group.command(name='capture',description='Save a versioned configuration backup now')
async def capture(i:discord.Interaction):
 if not await owner(i): return
 save_version(i.guild); await i.response.send_message('Configuration version saved.',ephemeral=True)

@security_group.command(name='versions',description='List recent configuration backup versions')
async def versions(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT id,ts FROM versions WHERE g=? ORDER BY id DESC LIMIT 20',(i.guild.id,)).fetchall()
 await i.response.send_message(embed=embed('RECOVERY VAULT','\n'.join(f'#{n} | <t:{int(t)}:F>' for n,t in rows) or 'No versions yet.'),ephemeral=True)

@security_group.command(name='export_version',description='Download a specific configuration backup')
async def export_version(i:discord.Interaction,version:int):
 if not await owner(i): return
 r=db.execute('SELECT payload FROM versions WHERE g=? AND id=?',(i.guild.id,version)).fetchone()
 if not r: return await i.response.send_message('Version not found.',ephemeral=True)
 await i.response.send_message(file=discord.File(io.BytesIO(r[0].encode()),filename=f'backup-{version}.json'),ephemeral=True)

@security_group.command(name='containment_history',description='Review roles targeted during containment')
async def containment_history(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT u,roles,ts FROM containment WHERE g=? ORDER BY id DESC LIMIT 10',(i.guild.id,)).fetchall()
 await i.response.send_message(embed=embed('CONTAINMENT HISTORY','\n'.join(f'{u} | <t:{int(t)}:R> | {r}' for u,r,t in rows)[:3900] or 'No records.'),ephemeral=True)

@bot.tree.command(description='Record a competitive match result')
@app_access(manage_guild=True)
async def result_add(i:discord.Interaction,opponent:str,ours:app_commands.Range[int,0,999],theirs:app_commands.Range[int,0,999]):
 db.execute('INSERT INTO results(g,opponent,ours,theirs,ts) VALUES(?,?,?,?,?)',(i.guild.id,opponent[:100],ours,theirs,time.time())); db.commit()
 await i.response.send_message(embed=embed('MATCH RESULT',f'**Our team {ours} — {theirs} {opponent[:100]}**'))

@bot.tree.command(description='Show competitive win draw loss record')
async def team_stats(i:discord.Interaction):
 rows=db.execute('SELECT ours,theirs FROM results WHERE g=?',(i.guild.id,)).fetchall(); w=sum(a>b for a,b in rows); d=sum(a==b for a,b in rows)
 await i.response.send_message(embed=embed('TEAM PERFORMANCE',f'Played: {len(rows)}\nWins: {w}\nDraws: {d}\nLosses: {len(rows)-w-d}\nWin rate: {100*w/max(1,len(rows)):.1f}%'))

@bot.tree.command(description='Record a private staff note for this ticket')
async def ticket_note(i:discord.Interaction,note:str):
 if not ticket_staff(i): return await i.response.send_message('Staff ticket command only.',ephemeral=True)
 db.execute('INSERT INTO notes(g,c,u,body,ts) VALUES(?,?,?,?,?)',(i.guild.id,i.channel_id,i.user.id,note[:1000],time.time())); db.commit()
 await i.response.send_message('Private staff note saved.',ephemeral=True)

@bot.tree.command(description='Review private staff notes for this ticket')
async def ticket_notes(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Staff ticket command only.',ephemeral=True)
 rows=db.execute('SELECT u,body FROM notes WHERE g=? AND c=? ORDER BY id DESC LIMIT 5',(i.guild.id,i.channel_id)).fetchall()
 await i.response.send_message(embed=embed('STAFF NOTES','\n'.join(f'{u}: {b[:650]}' for u,b in rows) or 'No notes.'),ephemeral=True)

@bot.tree.command(description='Remove a member timeout')
@app_access(moderate_members=True)
async def untimeout(i:discord.Interaction,member:discord.Member):
 if not can_moderate(i,member): return await i.response.send_message('Role hierarchy prevents this.',ephemeral=True)
 await member.timeout(None,reason=f'Removed by {i.user.id}'); await i.response.send_message('Timeout removed.',ephemeral=True)

@bot.tree.command(description='Show bot latency and server statistics')
async def botinfo(i:discord.Interaction):
 await i.response.send_message(embed=embed('MobulaRGN | SYSTEM',f'Gateway latency: {bot.latency*1000:.0f} ms\nServers: {len(bot.guilds)}\nCommands: {len(list(bot.tree.walk_commands()))}'))

for command in bot.tree.get_commands(): command.guild_only=True
# V6: operational controls and competitive registrations.
db.executescript("""CREATE TABLE IF NOT EXISTS cups(id INTEGER PRIMARY KEY AUTOINCREMENT,g INTEGER,name TEXT,capacity INTEGER,open INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS entries(cup INTEGER,u INTEGER,PRIMARY KEY(cup,u));""")
cups=app_commands.Group(name='cup',description='Tournament registrations',guild_only=True)
bot.tree.add_command(cups)
@cups.command(name='create',description='Create a tournament registration')
@app_access(manage_guild=True)
async def cup_create(i:discord.Interaction,name:str,capacity:app_commands.Range[int,2,256]):
 cur=db.execute('INSERT INTO cups(g,name,capacity) VALUES(?,?,?)',(i.guild_id,name[:100],capacity)); db.commit()
 await i.response.send_message(embed=embed('TOURNAMENT REGISTRATION',f'**{name[:100]}** | ID {cur.lastrowid} | {capacity} slots\nJoin using /cup join.'))
@cups.command(name='join',description='Register for a tournament')
async def cup_join(i:discord.Interaction,cup_id:int):
 with db:
  r=db.execute('SELECT capacity,open FROM cups WHERE id=? AND g=?',(cup_id,i.guild_id)).fetchone()
  if not r or not r[1]: msg='Registration unavailable.'
  elif db.execute('SELECT 1 FROM entries WHERE cup=? AND u=?',(cup_id,i.user.id)).fetchone(): msg='Already registered.'
  elif db.execute('SELECT COUNT(*) FROM entries WHERE cup=?',(cup_id,)).fetchone()[0]>=r[0]: msg='Tournament full.'
  else:
   db.execute('INSERT INTO entries VALUES(?,?)',(cup_id,i.user.id)); msg='Registration confirmed.'
 await i.response.send_message(msg,ephemeral=True)
@cups.command(name='leave',description='Withdraw your registration')
async def cup_leave(i:discord.Interaction,cup_id:int):
 with db:
  cur=db.execute('DELETE FROM entries WHERE cup=? AND u=? AND EXISTS(SELECT 1 FROM cups WHERE id=? AND g=? AND open=1)',(cup_id,i.user.id,cup_id,i.guild_id))
 await i.response.send_message('Withdrawn.' if cur.rowcount else 'No open registration found.',ephemeral=True)
@cups.command(name='list',description='List tournaments and remaining slots')
async def cup_list(i:discord.Interaction):
 rows=db.execute('SELECT c.id,c.name,c.capacity,c.open,COUNT(e.u) FROM cups c LEFT JOIN entries e ON c.id=e.cup WHERE c.g=? GROUP BY c.id ORDER BY c.id DESC LIMIT 20',(i.guild_id,)).fetchall()
 await i.response.send_message(embed=embed('TOURNAMENTS','\n'.join(f'#{n} | {name} | {used}/{cap} | '+('Open' if op else 'Closed') for n,name,cap,op,used in rows)[:3900] or 'No tournaments.'))
@cups.command(name='close',description='Close tournament registrations')
@app_access(manage_guild=True)
async def cup_close(i:discord.Interaction,cup_id:int):
 with db: cur=db.execute('UPDATE cups SET open=0 WHERE id=? AND g=?',(cup_id,i.guild_id))
 await i.response.send_message('Closed.' if cur.rowcount else 'Not found.',ephemeral=True)
@security_group.command(name='pause',description='Immediately disable automatic security punishment')
async def security_pause(i:discord.Interaction):
 if not await owner(i): return
 async with locks[i.guild_id]:
  put(i.guild_id,'security_mode','monitor')
 await i.response.send_message('Monitor-only mode enabled.',ephemeral=True)
@security_group.command(name='export_incidents',description='Export recent security events as JSON')
async def export_incidents(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT e,u,action,ts,result FROM incidents WHERE g=? ORDER BY ts DESC LIMIT 1000',(i.guild_id,)).fetchall()
 data=[dict(zip(('event','actor','action','timestamp','result'),r)) for r in rows]
 await i.response.send_message(file=discord.File(io.BytesIO(json.dumps(data,indent=2).encode()),filename='incidents.json'),ephemeral=True)
@bot.tree.command(description='Display all available slash commands')
@app_commands.guild_only()
async def commands_list(i:discord.Interaction):
 names=['/'+c.qualified_name for c in bot.tree.walk_commands() if isinstance(c,app_commands.Command)]
 await i.response.send_message(embed=embed('COMMAND DIRECTORY','\n'.join(sorted(names))[:4000]),ephemeral=True)
for command in bot.tree.get_commands(): command.guild_only=True
# V7: native Discord component layouts and prefix interface.
def brand(g):
 return get(g.id, 'brand', 'MobulaRGN') if g else 'MobulaRGN'
def card(*items):
 v=discord.ui.LayoutView(timeout=None)
 v.add_item(discord.ui.Container(*items))
 return v
def txt(s): return discord.ui.TextDisplay(s)
def sep(): return discord.ui.Separator()
class ApplicationPanel(discord.ui.LayoutView):
 def __init__(self,g=None):
  super().__init__(timeout=None)
  name=brand(g)
  parts=[txt(f'## 📋 Applications\nWant to represent the **{name}** name? Pick your division below and our team will review your application as soon as possible.'),sep()]
  for kind,label,desc in [('player','Player','Apply to join one of our teams.'),('support','Support','Questions, reports or anything else.'),('staff','Staff','Apply to join the staff team.'),('business','Business','Partnerships, sponsorships and other business inquiries.')]:
   b=discord.ui.Button(label=label,style=discord.ButtonStyle.secondary,custom_id=f'v7:application:{kind}')
   async def callback(i,kind=kind): await i.response.send_modal(TicketIntake(kind))
   b.callback=callback
   parts.extend([discord.ui.Section(txt({'player':'🎮 **Player Applications**','support':'🎟 **Support**','staff':'🛡 **Staff Applications**','business':'💼 **Business Inquiries**'}[kind]),txt(f'-# {desc}'),accessory=b),sep()])
  b=discord.ui.Button(label='Roster Requirements',style=discord.ButtonStyle.secondary,custom_id='v7:requirements')
  async def requirements_callback(i): await i.response.send_message(view=requirements_panel(i.guild),ephemeral=True)
  b.callback=requirements_callback
  staff_button=discord.ui.Button(label='Staff Requirements',style=discord.ButtonStyle.secondary,custom_id='v8:staffreq')
  async def staff_callback(i): await i.response.send_message(view=card(txt(f'## {brand(i.guild)} Staff Requirements'),sep(),txt(get(i.guild.id,'staff_requirements','Staff requirements have not been configured.'))),ephemeral=True)
  staff_button.callback=staff_callback
  parts.extend([txt(f'📋 **{name} Requirements**\n-# Before applying, please read the requirements.'),discord.ui.ActionRow(staff_button,b),sep(),txt('**⚠ Before you apply**\n• One open application per person.\n• Make sure you meet the requirements first.')])
  self.add_item(discord.ui.Container(*parts))
def requirements_panel(g):
 body=get(g.id,'requirements_text','')
 heading=txt(f'## ◎ {brand(g)} Team Requirements\nFind the division that fits you and make sure you meet its requirements before applying.')
 if g.icon: heading=discord.ui.Section(heading,accessory=discord.ui.Thumbnail(g.icon.url))
 if body: return card(heading,sep(),txt(body))
 return card(heading,sep(),txt('🏆 **Competitive**\n'+get(g.id,'competitive_requirements','Requirements have not been configured.')),sep(),txt('🎥 **Content**\n'+get(g.id,'content_requirements','Requirements have not been configured.')))

CATEGORIES={'Moderation':('Bans, timeouts, warnings and channel tools.','kick warn warnings unwarn timeout untimeout'), 'Security':('Anti-nuke, anti-spam and permission monitoring.','security automod'), 'Tickets':('Commands staff use inside tickets.','close ticket_claim ticket_release ticket_stats ticket_note ticket_notes'), 'Engagement':('Polls and AFK.','afk poll'), 'Fun & Info':('Games and server info.','ping serverinfo coinflip roll'), 'Admin':('Bot setup tools.','setup panel brand requirements_set commands_list status'), 'Esports':('Competitive team management.','roster roster_add tryout matches match_add team_stats cup')}
def help_panel(g):
 menu=discord.ui.Select(placeholder='Pick a category',custom_id='v7:help',options=[discord.SelectOption(label=k,description=v[0]) for k,v in CATEGORIES.items()])
 async def choose(i):
  name=menu.values[0]; desc,names=CATEGORIES[name]; lines=[]
  for n in names.split():
   c=bot.get_command(n); a=bot.tree.get_command(n)
   if c: lines.append(f'`.{n}` — {c.help or "View command"}')
   elif a: lines.append(f'`/{n}` — {getattr(a,"description","Command group")}')
  await i.response.send_message(view=card(txt(f'## {name}\n{desc}'),sep(),txt('\n'.join(lines) or 'No commands.'),txt(f'-# {brand(i.guild)} · Help')),ephemeral=True)
 menu.callback=choose
 return card(txt(f'## 📖 {brand(g)} Commands\nPrefix is `.`. Pick a category below to see its commands, or use `.help command` for details.'),sep(),txt('\n'.join(f'**{k}**\n-# {v[0]}' for k,v in CATEGORIES.items())),discord.ui.ActionRow(menu),txt(f'-# {brand(g)} · Help'))
bot.remove_command('help')
@bot.command(name='help')
@commands.guild_only()
async def prefix_help(ctx,*,command=None):
 """Open the command directory."""
 if command:
  c=bot.get_command(command); a=bot.tree.get_command(command)
  if c or a: return await ctx.reply(view=card(txt(f'## {command}'),txt((c.help or 'No description.') if c else getattr(a,'description','Command group')),txt(f'-# {brand(ctx.guild)} · Help')),mention_author=False)
  return await ctx.reply('Command not found.',mention_author=False)
 await ctx.reply(view=help_panel(ctx.guild),mention_author=False)
@bot.command(name='ticketpanel')
@commands.guild_only()
@prefix_access(administrator=True)
async def prefix_panel(ctx):
 """Publish the application panel."""
 await ctx.send(view=ApplicationPanel(ctx.guild))
@bot.command(name='requirements')
@commands.guild_only()
async def prefix_requirements(ctx):
 """Show team requirements."""
 await ctx.send(view=requirements_panel(ctx.guild))
@bot.tree.command(name='requirements',description='Show team requirements')
@app_commands.guild_only()
async def requirements_slash(i): await i.response.send_message(view=requirements_panel(i.guild))
@bot.tree.command(name='requirements_set',description='Set the team requirements text')
@app_commands.guild_only()
async def requirements_set(i:discord.Interaction,text:str):
 if not await owner(i): return
 if len(text)>3500: return await i.response.send_message('Maximum 3500 characters.',ephemeral=True)
 put(i.guild_id,'requirements_text',text); await i.response.send_message('Saved.',ephemeral=True)
@bot.tree.command(name='brand',description='Set your esports team name')
@app_commands.guild_only()
async def brand_set(i:discord.Interaction,name:str):
 if not await owner(i): return
 name=name.strip()
 if not 2 <= len(name) <= 32:
  return await i.response.send_message('Brand name must be 2–32 characters.',ephemeral=True)
 put(i.guild_id,'brand',name)
 await i.response.send_message(f'Brand name saved as **{name}**.',ephemeral=True)
db.execute('CREATE TABLE IF NOT EXISTS afk(g INTEGER,u INTEGER,reason TEXT,PRIMARY KEY(g,u))'); db.commit()
@bot.command()
@commands.guild_only()
async def afk(ctx,*,reason='Away'):
 """Set your AFK status."""
 db.execute('INSERT OR REPLACE INTO afk VALUES(?,?,?)',(ctx.guild.id,ctx.author.id,reason[:200])); db.commit()
 await ctx.reply(view=card(txt(f'🌙 {ctx.author.mention} is now AFK\n-# Send any message to come back.'),txt(f'-# {brand(ctx.guild)} · AFK')),mention_author=False)
@bot.listen('on_message')
async def afk_listener(m):
 if not m.guild or m.author.bot or m.content.startswith(('.afk','!afk')): return
 key=(m.guild.id,m.author.id)
 if db.execute('DELETE FROM afk WHERE g=? AND u=?',key).rowcount:
  db.commit(); await m.reply(view=card(txt('Welcome back! Your AFK status has been removed.')),mention_author=False)
 for member in m.mentions[:3]:
  r=db.execute('SELECT reason FROM afk WHERE g=? AND u=?',(m.guild.id,member.id)).fetchone()
  if r: await m.reply(view=card(txt(f'🌙 {member.mention} is AFK: {r[0]}')),mention_author=False)
@bot.command()
async def ping(ctx):
 """Check bot latency."""
 await ctx.reply(view=card(txt(f'🏓 {round(bot.latency*1000)} ms')),mention_author=False)
@bot.command()
@commands.guild_only()
async def serverinfo(ctx):
 """Show server information."""
 await ctx.send(view=card(txt(f'## {ctx.guild.name}\nMembers: {ctx.guild.member_count}\nChannels: {len(ctx.guild.channels)}')))
import random
@bot.command()
async def coinflip(ctx):
 """Flip a coin."""
 await ctx.send(view=card(txt(random.choice(['Heads','Tails']))))
@bot.command()
async def roll(ctx):
 """Roll a six-sided die."""
 await ctx.send(view=card(txt(f'🎲 {random.randint(1,6)}')))
@bot.command()
@commands.guild_only()
@prefix_access(manage_messages=True)
async def poll(ctx,*,question:str):
 """Create a yes/no poll."""
 p=discord.Poll(question=question[:300],duration=datetime.timedelta(hours=24)); p.add_answer(text='Yes'); p.add_answer(text='No'); await ctx.send(poll=p)
@bot.command(name='security')
@commands.guild_only()
@prefix_access(manage_guild=True)
async def prefix_security(ctx):
 """Open security settings summary."""
 await ctx.send(view=card(txt(f'## 🛡 {brand(ctx.guild)} Security\nUse `/security status` for the current settings and `/security configure` to change protection.')))

import typing

@bot.tree.command(description='Configure a separate category for each application type')
@app_commands.guild_only()
async def application_categories(i:discord.Interaction,player:discord.CategoryChannel,support:discord.CategoryChannel,staff:discord.CategoryChannel,business:discord.CategoryChannel):
 if not await owner(i): return
 for k,v in [('player',player),('support',support),('staff',staff),('business',business)]: put(i.guild_id,'category_'+k,v.id)
 await i.response.send_message('Application categories saved.',ephemeral=True)
@bot.tree.command(description='Set competitive, content or staff requirements')
@app_commands.guild_only()
async def division_requirements(i:discord.Interaction,division:typing.Literal['competitive','content','staff'],text:str):
 if not await owner(i): return
 if len(text)>1800: return await i.response.send_message('Maximum 1800 characters.',ephemeral=True)
 put(i.guild_id,division+'_requirements',text); put(i.guild_id,'requirements_text','')
 await i.response.send_message('Requirements saved.',ephemeral=True)

# V9: persistent verification, FAQ responses and ticket decisions.
class VerifyPanel(discord.ui.View):
 def __init__(self): super().__init__(timeout=None)
 @discord.ui.button(label='Verify',style=discord.ButtonStyle.secondary,custom_id='current:verify')
 async def verify(self,i,b):
  g=i.guild; role=g.get_role(int(get(g.id,'verify_role')))
  if not role or role.is_default() or role.managed or role.permissions.value & ~discord.Permissions(view_channel=True,send_messages=True,read_message_history=True,connect=True,speak=True).value or role>=g.me.top_role:
   return await i.response.send_message('Verification role is unavailable or unsafe.',ephemeral=True)
  if (discord.utils.utcnow()-i.user.created_at).days<int(get(g.id,'verify_age','3')): return await i.response.send_message('Your account is too new.',ephemeral=True)
  await i.user.add_roles(role,reason='Member verification'); await i.response.send_message('Verified.',ephemeral=True)
@bot.tree.command(description='Configure and publish a verification panel')
@app_commands.guild_only()
async def verification(i:discord.Interaction,role:discord.Role,minimum_days:app_commands.Range[int,0,365]=3):
 if not await owner(i): return
 if role.is_default() or role.managed or role>=i.guild.me.top_role or role.permissions.value & ~discord.Permissions(view_channel=True,send_messages=True,read_message_history=True,connect=True,speak=True).value: return await i.response.send_message('Choose a basic member role without privileged permissions.',ephemeral=True)
 put(i.guild_id,'verify_role',role.id); put(i.guild_id,'verify_age',minimum_days)
 await i.response.send_message(embed=embed('Verification','Select Verify to access the community.'),view=VerifyPanel())
db.execute('CREATE TABLE IF NOT EXISTS faq(g INTEGER,k TEXT,v TEXT,PRIMARY KEY(g,k))'); db.commit()
@bot.tree.command(description='Set an exact keyword response')
@app_commands.guild_only()
async def autoresponse(i:discord.Interaction,keyword:str,response:str):
 if not await owner(i): return
 keyword=keyword.strip().casefold()
 if not keyword or len(keyword)>100 or len(response)>1500: return await i.response.send_message('Invalid length.',ephemeral=True)
 db.execute('INSERT OR REPLACE INTO faq VALUES(?,?,?)',(i.guild_id,keyword,response)); db.commit(); await i.response.send_message('Response saved.',ephemeral=True)
@bot.listen('on_message')
async def faq_listener(m):
 if not m.guild or m.author.bot: return
 r=db.execute('SELECT v FROM faq WHERE g=? AND k=?',(m.guild.id,m.content.strip().casefold())).fetchone()
 if r: await m.reply(r[0],mention_author=False,allowed_mentions=discord.AllowedMentions.none())
@bot.tree.command(description='Record an application decision in the ticket')
@app_commands.guild_only()
async def application_decision(i:discord.Interaction,decision:typing.Literal['Accepted','Denied','Under review'],reason:str):
 g=i.guild; staff=g.get_role(int(get(g.id,'staff'))); c=i.channel
 if not isinstance(c,discord.TextChannel) or not (c.topic or '').startswith('esports:') or not (manager(g,i.user) or staff in i.user.roles): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 with db: db.execute('INSERT OR REPLACE INTO ticket_decisions VALUES(?,?,?,?,?,?)',(g.id,c.id,i.user.id,decision,reason[:1500],time.time()))
 await i.response.send_message(view=card(txt(f'## Application · {decision}'),sep(),txt(reason[:1500]),txt(f'-# Reviewed by {i.user.display_name}')))
 await log(g,'Application decision',f'{c.id}: {decision} by {i.user.id}')
@bot.command(name='applications')
@commands.guild_only()
@prefix_access(administrator=True)
async def applications_prefix(ctx):
 """Publish the application panel."""
 await ctx.send(view=ApplicationPanel(ctx.guild))
@bot.command(name='userinfo')
@commands.guild_only()
async def userinfo_prefix(ctx,member:discord.Member=None):
 """Display member information."""
 member=member or ctx.author
 await ctx.reply(view=card(txt(f'## {member.display_name}\nAccount created: <t:{int(member.created_at.timestamp())}:D>\nJoined: '+(f'<t:{int(member.joined_at.timestamp())}:D>' if member.joined_at else 'Unknown')),txt(f'-# {brand(ctx.guild)} · Member info')),mention_author=False)
CATEGORIES['Admin']=(CATEGORIES['Admin'][0],CATEGORIES['Admin'][1]+' verification autoresponse applications')
CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' application_decision')
CATEGORIES['Fun & Info']=(CATEGORIES['Fun & Info'][0],CATEGORIES['Fun & Info'][1]+' userinfo')

@bot.command(name='sync')
@commands.guild_only()
async def sync_here(ctx):
 if not manager(ctx.guild,ctx.author): return await ctx.reply('Server owner or designated bot manager only.')
 async with ctx.typing():
  synced=await sync_guild(ctx.guild)
 await ctx.reply(f'Synced {len(synced)} commands in this server. Reopen Discord if needed.')

@bot.event
async def on_command_error(ctx,error):
 if isinstance(error,commands.CommandNotFound): return
 if isinstance(error,commands.UserInputError):
  usage = f'.{ctx.command.qualified_name} {ctx.command.signature}'.strip() if ctx.command else 'Check the command syntax.'
  return await ctx.reply(f'Usage: {usage}',mention_author=False)
 if isinstance(error,commands.MissingPermissions): return await ctx.reply('You are missing: '+', '.join(error.missing_permissions),mention_author=False)
 if isinstance(error,commands.BotMissingPermissions): return await ctx.reply('MobulaRGN is missing: '+', '.join(error.missing_permissions),mention_author=False)
 if isinstance(error,commands.CommandOnCooldown): return await ctx.reply(f'Try again in {error.retry_after:.0f} seconds.',mention_author=False)
 if isinstance(error,commands.CheckFailure): return await ctx.reply('You do not have permission to use this command here.',mention_author=False)
 logger.error('Prefix command failed: %r',error,exc_info=(type(error),error,error.__traceback__))
 await ctx.reply('Command failed. Check Railway logs and bot channel permissions.',mention_author=False)

@bot.tree.command(name='ticketpanel',description='Publish the application panel')
@app_commands.guild_only()
async def ticketpanel_slash(i:discord.Interaction):
 if not await owner(i): return
 await i.response.send_message(view=ApplicationPanel(i.guild))

command_sync_lock = asyncio.Lock()

async def sync_guild(guild):
 if guild.id != TARGET_GUILD_ID: return []
 async with command_sync_lock:
  # Keep local global definitions as templates, but remove remote global registrations.
  bot.tree.clear_commands(guild=guild)
  bot.tree.copy_global_to(guild=guild)
  result=await bot.tree.sync(guild=guild)
  templates=bot.tree.get_commands()
  bot.tree.clear_commands(guild=None)
  try:
   await bot.tree.sync()
  finally:
   for command in templates:
    bot.tree.add_command(command, override=True)
  logger.info('Synced %s guild commands; removed global registrations',len(result))
  return result

@bot.event
async def on_guild_join(guild):
 if guild.id != TARGET_GUILD_ID: return
 try: await sync_guild(guild)
 except discord.HTTPException: logger.exception("Guild sync failed")

@bot.tree.command(name='resync',description='Refresh commands for this server')
@app_commands.guild_only()
async def resync(i:discord.Interaction):
 if not await owner(i): return
 await i.response.defer(ephemeral=True)
 result=await sync_guild(i.guild)
 await i.followup.send(f'Synced {len(result)} commands.',ephemeral=True)

@bot.tree.command(name='applications',description='Publish the application panel')
@app_commands.guild_only()
async def applications_slash(i:discord.Interaction):
 await ticketpanel_slash.callback(i)

class SetupView(discord.ui.View):
 def __init__(self,g,uid):
  super().__init__(timeout=600); self.g=g; self.uid=uid
  self.category=g.get_channel(int(get(g.id,'category'))); self.staff=g.get_role(int(get(g.id,'staff'))); self.logs=g.get_channel(int(get(g.id,'logs'))); self.welcome=g.get_channel(int(get(g.id,'welcome')))
 async def interaction_check(self,i):
  if i.user.id==self.uid and manager(i.guild,i.user): return True
  await i.response.send_message('Only the setup manager can use this panel.',ephemeral=True); return False
 @discord.ui.select(cls=discord.ui.ChannelSelect,channel_types=[discord.ChannelType.category],placeholder='Select ticket category',row=0)
 async def category_select(self,i,select):
  self.category=self.g.get_channel(select.values[0].id); await i.response.send_message('Ticket category selected.',ephemeral=True)
 @discord.ui.select(cls=discord.ui.RoleSelect,placeholder='Select staff role',row=1)
 async def staff_select(self,i,select):
  self.staff=self.g.get_role(select.values[0].id); await i.response.send_message('Staff role selected.',ephemeral=True)
 @discord.ui.select(cls=discord.ui.ChannelSelect,channel_types=[discord.ChannelType.text],placeholder='Select private logs channel',row=2)
 async def logs_select(self,i,select):
  self.logs=self.g.get_channel(select.values[0].id); await i.response.send_message('Logs channel selected.',ephemeral=True)
 @discord.ui.select(cls=discord.ui.ChannelSelect,channel_types=[discord.ChannelType.text],placeholder='Welcome channel (optional)',min_values=0,row=3)
 async def welcome_select(self,i,select):
  self.welcome=self.g.get_channel(select.values[0].id) if select.values else None; await i.response.send_message('Welcome channel updated.',ephemeral=True)
 @discord.ui.button(label='Save setup',style=discord.ButtonStyle.success,row=4)
 async def save(self,i,button):
  problem=validate_setup(self.g,self.category,self.staff,self.logs,self.welcome)
  if problem: return await i.response.send_message(problem,ephemeral=True)
  save_setup(self.g,self.category,self.staff,self.logs,self.welcome)
  await i.response.edit_message(content='Configuration saved. Run `.ticketpanel` in your ticket channel.',view=None); self.stop()
@bot.command(name='setup')
@commands.guild_only()
async def setup_prefix(ctx):
 if not manager(ctx.guild,ctx.author): return await ctx.reply('Server owner or designated manager only.')
 await ctx.reply('**MobulaRGN Setup**\nSelect your channels and staff role, then press Save.',view=SetupView(ctx.guild,ctx.author.id),mention_author=False)

def validate_setup(g,category,staff,logs,welcome):
 if not isinstance(category,discord.CategoryChannel) or not isinstance(staff,discord.Role) or not isinstance(logs,discord.TextChannel): return "Select a ticket category, staff role and private logs channel first."
 if any(x.guild.id!=g.id for x in (category,staff,logs) if x): return 'Select objects from this server.'
 if staff.is_default(): return 'Choose a dedicated staff role.'
 if logs.permissions_for(g.default_role).view_channel: return 'Choose a private logs channel.'
 if not all(getattr(logs.permissions_for(g.me),x) for x in ('view_channel','send_messages','attach_files','embed_links')): return 'The bot needs View Channel, Send Messages, Attach Files and Embed Links in logs.'
 if not all(getattr(category.permissions_for(g.me),x) for x in ('view_channel','manage_channels','manage_roles')): return 'The bot needs View Channel, Manage Channels and Manage Roles in the ticket category.'
 return None

def save_setup(g,category,staff,logs,welcome):
 with db:
  db.executemany('INSERT OR REPLACE INTO config VALUES(?,?,?)',[(g.id,k,str(v)) for k,v in [('category',category.id),('staff',staff.id),('logs',logs.id),('welcome',welcome.id if welcome else 0)]])

for command in bot.tree.get_commands(): command.guild_only=True


db.execute('CREATE TABLE IF NOT EXISTS ticket_meta(g INTEGER,c INTEGER,u INTEGER,kind TEXT,priority TEXT,opened REAL,PRIMARY KEY(g,c))')
db.commit()
db.executescript('CREATE INDEX IF NOT EXISTS ticket_meta_owner ON ticket_meta(g,u); CREATE INDEX IF NOT EXISTS ticket_meta_priority ON ticket_meta(g,priority,opened); CREATE INDEX IF NOT EXISTS warnings_member ON warnings(g,u,ts); CREATE INDEX IF NOT EXISTS claims_staff ON claims(g,u);')
db.executescript('CREATE INDEX IF NOT EXISTS ticket_meta_owner ON ticket_meta(g,u); CREATE INDEX IF NOT EXISTS ticket_meta_priority ON ticket_meta(g,priority,opened); CREATE INDEX IF NOT EXISTS warnings_member ON warnings(g,u,ts); CREATE INDEX IF NOT EXISTS claims_staff ON claims(g,u);')
close_locks=defaultdict(asyncio.Lock)

def ticket_authorized(i):
 return bool(i.guild and i.guild.id==TARGET_GUILD_ID and isinstance(i.channel,discord.TextChannel) and (i.channel.topic or '').startswith('esports:') and (i.channel.topic==f'esports:{i.user.id}' or staff_access(i)))

class CloseConfirm(discord.ui.View):
 def __init__(self,user,reason):
  super().__init__(timeout=60); self.user=user; self.reason=reason
 async def interaction_check(self,i):
  if i.user.id==self.user and ticket_authorized(i): return True
  await i.response.send_message('Not authorized.',ephemeral=True); return False
 @discord.ui.button(label='Confirm close',style=discord.ButtonStyle.danger)
 async def confirm(self,i,b):
  await i.response.defer(ephemeral=True)
  g=i.guild; c=i.channel
  async with close_locks[c.id]:
   if not g.get_channel(c.id): return await i.followup.send('Ticket already closed.',ephemeral=True)
   dest=g.get_channel(int(get(g.id,'logs')))
   if not isinstance(dest,discord.TextChannel) or dest.id==c.id or dest.permissions_for(g.default_role).view_channel: return await i.followup.send('Configure a separate private logs channel first.',ephemeral=True)
   try:
    lines=[]
    async for m in c.history(limit=None,oldest_first=True):
     lines.append(f'{m.created_at.isoformat()} | {m.author} ({m.author.id}): {m.content}'+(' | Attachments: '+', '.join(a.filename for a in m.attachments) if m.attachments else ''))
    data='\n'.join(lines).encode('utf-8')
    if len(data)>g.filesize_limit: return await i.followup.send('Transcript exceeds upload limit. Ticket left open.',ephemeral=True)
    await dest.send(embed=embed('Ticket closed',f'{c.name} | Closed by {i.user.id} | {self.reason}'),file=discord.File(io.BytesIO(data),filename=f'ticket-{c.id}.txt'),allowed_mentions=discord.AllowedMentions.none())
    await c.delete(reason=f'Ticket closed by {i.user.id}')
   except discord.HTTPException:
    logger.exception('Ticket close failed'); return await i.followup.send('Close failed; check logs and channel permissions.',ephemeral=True)
   with db:
    db.execute('DELETE FROM claims WHERE g=? AND c=?',(g.id,c.id))
    db.execute('DELETE FROM ticket_meta WHERE g=? AND c=?',(g.id,c.id))
   self.stop()
   await i.followup.send('Ticket closed and transcript saved.',ephemeral=True)
 @discord.ui.button(label='Cancel',style=discord.ButtonStyle.secondary)
 async def cancel(self,i,b):
  await i.response.edit_message(content='Closure cancelled.',view=None); self.stop()

@bot.tree.command(description='View ticket details and assigned staff')
async def ticket_details(i:discord.Interaction):
 if not ticket_authorized(i): return await i.response.send_message('Ticket only.',ephemeral=True)
 r=db.execute('SELECT kind,priority,opened FROM ticket_meta WHERE g=? AND c=?',(i.guild_id,i.channel_id)).fetchone()
 claim=db.execute('SELECT u FROM claims WHERE g=? AND c=?',(i.guild_id,i.channel_id)).fetchone()
 kind,priority,opened=r or ('Existing ticket','Normal',i.channel.created_at.timestamp())
 state=db.execute('SELECT state FROM ticket_workflow WHERE g=? AND c=?',(i.guild_id,i.channel_id)).fetchone()
 state=state[0] if state else 'Open'
 await i.response.send_message(view=card(txt('## MobulaRGN™ Ticket Details'),sep(),txt(f'**Type:** {kind}\n**Priority:** {priority}\n**Status:** {state}\n**Opened:** <t:{int(opened)}:R>\n**Assigned:** '+(f'<@{claim[0]}>' if claim else 'Unassigned'))),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description="Set this ticket priority")
async def ticket_priority(i:discord.Interaction,priority:typing.Literal['Low','Normal','High','Urgent']):
 if not ticket_authorized(i) or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 with db:
  db.execute('INSERT OR IGNORE INTO ticket_meta VALUES(?,?,?,?,?,?)',(i.guild_id,i.channel_id,int(i.channel.topic.split(':')[1]),'Existing ticket','Normal',i.channel.created_at.timestamp()))
  db.execute('UPDATE ticket_meta SET priority=? WHERE g=? AND c=?',(priority,i.guild_id,i.channel_id))
 await i.response.send_message(view=card(txt(f'## Ticket priority · {priority}'),txt(f'-# Updated by {i.user.display_name}')),allowed_mentions=discord.AllowedMentions.none())

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_details ticket_priority')

class TicketControls(discord.ui.LayoutView):
 def __init__(self):
  super().__init__(timeout=None)
  self.add_item(self.row())
 @staticmethod
 def row():
  row=discord.ui.ActionRow()
  for label,key,handler in [('Claim','claim',ticket_claim),('Release','release',ticket_release),('Close','close',close),('Details','details',ticket_details)]:
   b=discord.ui.Button(label=label,custom_id='precise:ticket:'+key,style=discord.ButtonStyle.secondary)
   async def callback(i,handler=handler):
    try: await handler.callback(i)
    except discord.HTTPException as e: await error(i,e)
   b.callback=callback; row.add_item(b)
  return row

@bot.command(name='diagnose')
@commands.guild_only()
async def diagnose(ctx):
 """Check configuration and command registration."""
 if not manager(ctx.guild,ctx.author): return await ctx.reply('Bot manager only.')
 g=ctx.guild
 issue=validate_setup(g,g.get_channel(int(get(g.id,'category'))),g.get_role(int(get(g.id,'staff'))),g.get_channel(int(get(g.id,'logs'))),g.get_channel(int(get(g.id,'welcome'))))
 p=g.me.guild_permissions
 checks={'Correct target server':g.id==TARGET_GUILD_ID,'Database integrity':db.execute('PRAGMA integrity_check').fetchone()[0]=='ok','View channels':p.view_channel,'Send messages':p.send_messages,'Embed links':p.embed_links,'Read message history':p.read_message_history,'Manage channels':p.manage_channels,'Manage roles':p.manage_roles,'Audit log access':p.view_audit_log,'Message content intent':bot.intents.message_content,'Members intent':bot.intents.members}
 status='\n'.join(f'{"OK" if value else "CHECK"} • {label}' for label,value in checks.items())
 await ctx.reply(view=card(txt('## MobulaRGN Diagnostics'),sep(),txt(f'Setup: {issue or "Ready"}\nTarget server: {TARGET_GUILD_ID}\nPrefix commands: {len(bot.commands)}\nSlash commands: {len(list(bot.tree.walk_commands()))}\nDatabase: {db.execute("PRAGMA integrity_check").fetchone()[0]}'),sep(),txt(status)))

async def view_error(self,i,exc,item):
 logger.error('Component failed: %r',exc,exc_info=(type(exc),exc,exc.__traceback__))
 try:
  if i.response.is_done(): await i.followup.send('Action failed. Check bot permissions and Railway logs.',ephemeral=True)
  else: await i.response.send_message('Action failed. Check bot permissions and Railway logs.',ephemeral=True)
 except discord.HTTPException: logger.exception('Could not report component error')
for cls in (SetupView,ApplicationPanel,Ticket,TicketControls,VerifyPanel): cls.on_error=view_error


# Single-send merger announcement; never broadcasts across channels.
@bot.hybrid_command(name='spam', description='Publish the MobulaRGN merger announcement once')
@commands.guild_only()
async def merger_announcement(ctx):
 if ctx.author.id != MANAGER_ID or not ctx.author.guild_permissions.manage_guild:
  return await ctx.reply('Authorized manager with Manage Server permission only.', mention_author=False)
 if not ctx.channel.permissions_for(ctx.author).mention_everyone or not ctx.channel.permissions_for(ctx.guild.me).mention_everyone:
  return await ctx.reply('Both you and the bot need Mention Everyone permission here.', mention_author=False)
 if not ctx.channel.permissions_for(ctx.guild.me).send_messages:
  return await ctx.reply('Missing Send Messages permission.', mention_author=False)
 now=int(time.time())
 if now-int(get(ctx.guild.id,'merger_last_sent','0'))<3600:
  return await ctx.reply('Announcement cooldown: one hour per server.', mention_author=False)
 put(ctx.guild.id,'merger_last_sent',now)
 if ctx.interaction: await ctx.defer(ephemeral=True)
 await ctx.channel.send('@everyone **MobulaRGN announcement**\n\nThere is a new update from the MobulaRGN team. Check the latest server information and announcements for details.', allowed_mentions=discord.AllowedMentions(everyone=True,users=False,roles=False,replied_user=False))
 if ctx.interaction: await ctx.send('Announcement published.',ephemeral=True)

@bot.hybrid_command(name='status', description='Change MobulaRGN activity and online status')
@commands.guild_only()
async def current_status(ctx, mode: str = 'show', state: str = 'online', *, text: str = ''):
 """Set activity: .status watching online MobulaRGN Esports; modes: playing, watching, listening, competing, tickets, clear, show."""
 if not manager(ctx.guild, ctx.author):
  return await ctx.reply('Server owner or designated bot manager only.', mention_author=False)
 mode, state = mode.lower(), state.lower()
 if mode == 'show':
  return await ctx.reply('MobulaRGN mode: '+get(ctx.guild.id,'presence_mode','tickets')+' | Status: '+get(ctx.guild.id,'presence_state','online')+'\nActivity: '+(get(ctx.guild.id,'presence_text','') or '(automatic or empty)'), mention_author=False)
 if mode not in ('playing','watching','listening','competing','tickets','clear') or state not in ('online','idle','dnd','invisible'):
  return await ctx.reply('Modes: playing, watching, listening, competing, tickets, clear. States: online, idle, dnd, invisible.', mention_author=False)
 text = text.strip()
 if mode not in ('tickets','clear') and not 1 <= len(text) <= 128:
  return await ctx.reply('Enter activity text (1–128 characters).', mention_author=False)
 if mode in ('tickets','clear'): text = ''
 if ctx.interaction: await ctx.defer(ephemeral=True)
 async with presence_lock:
  await apply_current_presence(mode,text,state)
  put(ctx.guild.id,'presence_mode',mode)
  put(ctx.guild.id,'presence_text',text)
  put(ctx.guild.id,'presence_state',state)
 await ctx.send('MobulaRGN status updated and saved.', ephemeral=True) if ctx.interaction else await ctx.reply('MobulaRGN status updated and saved.', mention_author=False)

@bot.hybrid_command(name='welcome',description='Configure or preview the MobulaRGN welcome message')
@commands.guild_only()
async def welcome_settings(ctx, action: str='show', channel: discord.TextChannel=None, *, value: str=''):
 if not manager(ctx.guild,ctx.author): return await ctx.reply('Server owner or designated manager only.')
 g=ctx.guild; action=action.lower(); value=value.strip()
 if action=='show':
  return await ctx.reply('**Welcome settings**\n`.welcome channel #welcome`\n`.welcome rules #rules`\n`.welcome tickets #tickets`\n`.welcome requirements #requirements`\n`/welcome action:ping value:on or off`\nUse `/welcome` action:message value:Your text (supports {user}, {server}, {count})\n`.welcome banner` (use slash value for URL)\n`.welcome test` • `.welcome off`\nFor message and banner, use `/welcome` and fill action and value.')
 if action in ('channel','rules','tickets','applications','requirements'):
  if not channel or channel.guild.id!=g.id: return await ctx.reply('Select a text channel in this server.')
  if action=='channel' and not all(getattr(channel.permissions_for(g.me),p) for p in ('view_channel','send_messages','embed_links')): return await ctx.reply('MobulaRGN needs View Channel, Send Messages and Embed Links.')
  put(g.id,{'channel':'welcome','rules':'welcome_rules','tickets':'welcome_tickets','applications':'welcome_applications','requirements':'welcome_applications'}[action],channel.id)
 elif action=='message':
  if not 1<=len(value)<=1500: return await ctx.reply('Use /welcome action:message value:Your text (1–1500 characters).')
  put(g.id,'welcome_message',value)
 elif action=='banner':
  if value and (not value.startswith('https://') or len(value)>1000 or any(c.isspace() for c in value)): return await ctx.reply('Use a direct HTTPS image URL.')
  put(g.id,'welcome_banner',value)
 elif action=='ping':
  if value.lower() not in ('on','off'): return await ctx.reply('Use /welcome action:ping value:on or off.')
  put(g.id,'welcome_ping',int(value.lower()=='on'))
 elif action=='off': put(g.id,'welcome',0)
 elif action=='test':
  if ctx.interaction: await ctx.defer(ephemeral=True)
  dest=g.get_channel(int(get(g.id,'welcome')))
  if not isinstance(dest,discord.TextChannel): return await ctx.send('Set a welcome channel first.')
  await send_welcome(ctx.author,dest,preview=True)
  return await ctx.send('Welcome preview sent without a ping.')
 else: return await ctx.reply('Unknown action. Use .welcome show.')
 await ctx.reply('Welcome settings saved.',mention_author=False)

CATEGORIES['Admin']=(CATEGORIES['Admin'][0],CATEGORIES['Admin'][1]+' welcome')

@bot.check
async def target_prefix_check(ctx):
 return ctx.guild is not None and ctx.guild.id == TARGET_GUILD_ID

async def target_interaction_check(i):
 if i.guild_id == TARGET_GUILD_ID: return True
 if not i.response.is_done(): await i.response.send_message('MobulaRGN commands are configured for another server.', ephemeral=True)
 return False
bot.tree.interaction_check = target_interaction_check

# Additional defensive monitoring; no automatic punishment of new members.
raid_joins=defaultdict(deque)
raid_alert_at={}
@bot.listen('on_member_join')
async def current_raid_watch(member):
 g=member.guild
 if g.id != TARGET_GUILD_ID or member.bot or get(g.id,'raid_watch','1')!='1': return
 now=time.monotonic(); q=raid_joins[g.id]; q.append(now)
 while q and now-q[0]>30: q.popleft()
 if len(q)>=int(get(g.id,'raid_threshold','10')) and now-raid_alert_at.get(g.id,-1000)>=120:
  raid_alert_at[g.id]=now
  logger.warning('Join surge guild=%s count=%s',g.id,len(q))
  await security_notice(g,'SECURITY | JOIN SURGE',f'{len(q)} members joined in 30 seconds. Review verification and recent joins. No members automatically punished.')

@security_group.command(name='raid_watch',description='Configure join surge alerts')
async def current_raid_config(i:discord.Interaction,enabled:bool,threshold:app_commands.Range[int,5,100]=10):
 if not await owner(i): return
 put(i.guild_id,'raid_watch',int(enabled)); put(i.guild_id,'raid_threshold',threshold)
 await i.response.send_message(f'Join surge alerts: {enabled}; threshold: {threshold} joins in 30 seconds.',ephemeral=True)

@security_group.command(name='exposure',description='Review dangerous default permissions and privileged roles')
async def current_exposure(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild
 flags=('administrator','manage_guild','manage_roles','manage_channels','ban_members','kick_members','manage_webhooks','mention_everyone')
 default=[p for p in flags if getattr(g.default_role.permissions,p)]
 lines=['Default role: '+(', '.join(default) or 'No listed dangerous permissions')]
 for r in g.roles:
  if r.is_default(): continue
  active=[p for p in flags if getattr(r.permissions,p)]
  if active: lines.append(f'{r.name} ({r.id}): '+', '.join(active)+(' [not manageable]' if r.managed or r>=g.me.top_role else ''))
 await i.response.send_message(embed=embed('SECURITY | EXPOSURE', '\n'.join(lines)),ephemeral=True)

# Ticket Pro Plus: persistent workflow and staff queue.
db.execute('CREATE TABLE IF NOT EXISTS ticket_workflow(g INTEGER,c INTEGER,state TEXT,updated REAL,PRIMARY KEY(g,c))')
db.commit()

def ticket_staff(i):
 return ticket_authorized(i) and staff_access(i)

@bot.tree.command(description='Set ticket workflow status')
async def ticket_state(i:discord.Interaction,state:typing.Literal['Open','Waiting for member','Waiting for staff','Resolved']):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 with db:
  db.execute('INSERT OR REPLACE INTO ticket_workflow VALUES(?,?,?,?)',(i.guild_id,i.channel_id,state,time.time()))
 await i.response.send_message(view=card(txt('## Ticket status'),sep(),txt(f'**{state}**')),allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description='View open tickets ordered by priority and age')
async def ticket_queue(i:discord.Interaction):
 if not i.guild or i.guild.id!=TARGET_GUILD_ID or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute("SELECT m.c,m.kind,m.priority,m.opened,w.state FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c WHERE m.g=? ORDER BY CASE m.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Normal' THEN 2 ELSE 3 END,m.opened",(i.guild_id,)).fetchall()
 lines=[f'<#{c}> · {kind} · {priority} · {state or "Open"} · <t:{int(opened)}:R>' for c,kind,priority,opened,state in rows if i.guild.get_channel(c)]
 await i.response.send_message(embed=embed('MobulaRGN™ Ticket Queue', '\n'.join(lines[:25]) or 'No tracked open tickets.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description='Rename this ticket')
async def ticket_rename(i:discord.Interaction,name:str):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 import re
 name=re.sub(r'[^a-z0-9-]+','-',name.lower()).strip('-')[:80]
 if not name: return await i.response.send_message('Enter a valid ticket name.',ephemeral=True)
 await i.response.defer(ephemeral=True)
 await i.channel.edit(name=name,reason=f'Ticket renamed by {i.user.id}')
 await i.followup.send('Ticket renamed.',ephemeral=True)

@bot.listen('on_guild_channel_delete')
async def cleanup_ticket_workflow(channel):
 if channel.guild.id!=TARGET_GUILD_ID or not isinstance(channel,discord.TextChannel) or not (channel.topic or '').startswith('esports:'): return
 with db:
  for table in ('ticket_meta','ticket_workflow','claims'):
   db.execute(f'DELETE FROM {table} WHERE g=? AND c=?',(channel.guild.id,channel.id))

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_state ticket_queue ticket_rename')

# Recover deleted non-ticket channels only after matching a fresh audit entry.
@security_group.command(name='channel_recovery',description='Toggle automatic recovery of unauthorized channel deletions')
async def channel_recovery(i:discord.Interaction,enabled:bool):
 if not await owner(i): return
 put(i.guild_id,'channel_recovery',int(enabled))
 await i.response.send_message(f'Channel recovery: {"enabled" if enabled else "disabled"}.',ephemeral=True)

@bot.listen('on_guild_channel_delete')
async def recover_deleted_channel(channel):
 g=channel.guild
 if g.id!=TARGET_GUILD_ID or get(g.id,'security_level')=='0' or get(g.id,'channel_recovery','1')!='1': return
 if isinstance(channel,discord.TextChannel) and (channel.topic or '').startswith('esports:'): return
 if not g.me or not g.me.guild_permissions.view_audit_log or not g.me.guild_permissions.manage_channels: return
 if not isinstance(channel,(discord.TextChannel,discord.VoiceChannel,discord.StageChannel,discord.CategoryChannel,discord.ForumChannel)): return
 deleted_at=discord.utils.utcnow()
 try:
  entry=None
  for delay in (0,0.5,1,2,4):
   if delay: await asyncio.sleep(delay)
   async for e in g.audit_logs(limit=30,action=discord.AuditLogAction.channel_delete,after=deleted_at-datetime.timedelta(seconds=15)):
    if getattr(e.target,'id',None)==channel.id and abs((e.created_at-deleted_at).total_seconds())<=20:
     entry=e; break
   if entry: break
  if not entry or not entry.user_id or await trusted(g,entry.user_id): return
  if get(g.id,'channel_recovery','1')!='1' or get(g.id,'security_level')=='0': return
  # Do not recreate a private channel in an unknown category or with missing overwrites.
  if channel.category_id and not g.get_channel(channel.category_id):
   await security_notice(g,'CHANNEL RECOVERY SKIPPED',f'{channel.name}: parent category missing; manual recovery required.')
   return
  if len(channel.overwrites)!=len(channel._overwrites):
   await security_notice(g,'CHANNEL RECOVERY SKIPPED',f'{channel.name}: unresolved permission overwrites; manual recovery required.')
   return
  restored=await channel.clone(reason='MobulaRGN: unauthorized channel deletion recovery')
  try:
   await restored.edit(position=channel.position,reason='MobulaRGN: restore channel position')
  except discord.HTTPException: logger.warning('Could not restore position for %s',restored.id)
  with db:
   for key in ('category','category_player','category_support','category_staff','category_business','category_application','category_scrim','logs','welcome','welcome_rules','welcome_tickets','welcome_applications'):
    db.execute('UPDATE config SET v=? WHERE g=? AND k=? AND v=?',(str(restored.id),g.id,key,str(channel.id)))
  await security_notice(g,'CHANNEL RECOVERED',f'{channel.name}: {channel.id} -> {restored.id}; actor {entry.user_id}. Messages cannot be restored.')
 except Exception:
  logger.exception('Channel recovery failed for %s',channel.id)


class TicketIntake(discord.ui.Modal):
 def __init__(self,kind):
  super().__init__(title=f'{kind.title()} ticket')
  self.kind=kind
  self.subject=discord.ui.TextInput(label='Subject',max_length=100)
  self.details=discord.ui.TextInput(label='Tell us what you need',style=discord.TextStyle.paragraph,max_length=1500)
  self.add_item(self.subject); self.add_item(self.details)
 async def on_submit(self,i):
  await Ticket().open(i,self.kind,f'**Subject:** {self.subject.value}\n\n{self.details.value}')

@bot.tree.command(description='Request a member response in this ticket')
async def ticket_wait(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 with db: db.execute('INSERT OR REPLACE INTO ticket_workflow VALUES(?,?,?,?)',(i.guild_id,i.channel_id,'Waiting for member',time.time()))
 await i.response.send_message(view=card(txt('## Response requested'),txt('Please reply when you are ready so staff can continue helping.')))

@bot.tree.command(description='Return a resolved ticket to the open queue before deletion')
async def ticket_reopen(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 with db: db.execute('INSERT OR REPLACE INTO ticket_workflow VALUES(?,?,?,?)',(i.guild_id,i.channel_id,'Open',time.time()))
 await i.response.send_message('Ticket returned to the open queue.')

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_wait ticket_reopen')

# Ticket metrics and security diagnostics (persistent, private).
db.executescript("CREATE TABLE IF NOT EXISTS ticket_response(g INTEGER,c INTEGER,staff INTEGER,seconds REAL,PRIMARY KEY(g,c)); CREATE TABLE IF NOT EXISTS ticket_decisions(g INTEGER,c INTEGER,staff INTEGER,decision TEXT,reason TEXT,ts REAL,PRIMARY KEY(g,c));")

@bot.listen('on_message')
async def current_ticket_response(m):
 if not m.guild or m.guild.id!=TARGET_GUILD_ID or m.author.bot or not isinstance(m.channel,discord.TextChannel): return
 r=db.execute('SELECT u,opened FROM ticket_meta WHERE g=? AND c=?',(m.guild.id,m.channel.id)).fetchone()
 if not r or m.author.id==r[0]: return
 staff=m.guild.get_role(int(get(m.guild.id,'staff')))
 if not (manager(m.guild,m.author) or staff in m.author.roles): return
 with db: db.execute('INSERT OR IGNORE INTO ticket_response VALUES(?,?,?,?)',(m.guild.id,m.channel.id,m.author.id,max(0,time.time()-r[1])))

@bot.tree.command(description='Private staff response time report')
async def ticket_performance(i:discord.Interaction):
 if not i.guild or not staff_access(i): return await i.response.send_message('Staff only.',ephemeral=True)
 rows=db.execute('SELECT staff,COUNT(*),AVG(seconds) FROM ticket_response WHERE g=? GROUP BY staff ORDER BY COUNT(*) DESC LIMIT 20',(i.guild_id,)).fetchall()
 await i.response.send_message(embed=embed('First staff responses','\n'.join(f'<@{u}> · {n} tickets · average {sec/60:.1f} min' for u,n,sec in rows) or 'No responses recorded yet.'),ephemeral=True)

@bot.tree.command(description='Assign a ticket to a staff member')
async def ticket_assign(i:discord.Interaction,member:discord.Member):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 role=i.guild.get_role(int(get(i.guild_id,'staff')))
 if member.bot or not (manager(i.guild,member) or role in member.roles): return await i.response.send_message('Select a staff member.',ephemeral=True)
 with db: db.execute('INSERT OR REPLACE INTO claims VALUES(?,?,?)',(i.guild_id,i.channel_id,member.id))
 await i.response.send_message(embed=embed('Ticket assigned',member.display_name))

@security_group.command(name='audit_health',description='Inspect recent security outcomes and protection gaps')
async def audit_health(i:discord.Interaction):
 if not await owner(i): return
 rows=db.execute('SELECT result,COUNT(*) FROM incidents WHERE g=? AND ts>=? GROUP BY result ORDER BY COUNT(*) DESC LIMIT 15',(i.guild_id,time.time()-86400)).fetchall()
 p=i.guild.me.guild_permissions
 checks='\n'.join(f'{k}: {"OK" if getattr(p,k) else "MISSING"}' for k in ('view_audit_log','kick_members','manage_channels','manage_roles'))
 await i.response.send_message(embed=embed('Security health · last 24 hours',checks+'\n\n'+('\n'.join(f'{r}: {n}' for r,n in rows) or 'No recorded events.')),ephemeral=True)

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_performance ticket_assign')

# Staff dashboard and automatic workflow transitions.
@bot.tree.command(description='Private ticket workload dashboard')
async def ticket_dashboard(i:discord.Interaction):
 if not i.guild or i.guild_id!=TARGET_GUILD_ID or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute("SELECT m.c,m.priority,m.opened,COALESCE(w.state,'Open'),cl.u FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c LEFT JOIN claims cl ON m.g=cl.g AND m.c=cl.c WHERE m.g=?",(i.guild_id,)).fetchall()
 rows=[r for r in rows if i.guild.get_channel(r[0])]
 active=[r for r in rows if r[3]!='Resolved']
 body=f'Open: {len(active)}\nUnassigned: {sum(r[4] is None for r in active)}\nUrgent: {sum(r[1]=="Urgent" for r in active)}\nWaiting for staff: {sum(r[3]=="Waiting for staff" for r in active)}\nWaiting for member: {sum(r[3]=="Waiting for member" for r in active)}\nResolved: {len(rows)-len(active)}'
 if active: body+=f'\nOldest: <#{min(active,key=lambda r:r[2])[0]}>'
 await i.response.send_message(embed=embed('MobulaRGN • Ticket dashboard',body),ephemeral=True)

@bot.listen('on_message')
async def ticket_member_reply(m):
 if not m.guild or m.guild.id!=TARGET_GUILD_ID or m.author.bot or not isinstance(m.channel,discord.TextChannel): return
 with db:
  db.execute("UPDATE ticket_workflow SET state='Waiting for staff',updated=? WHERE g=? AND c=? AND state='Waiting for member' AND EXISTS(SELECT 1 FROM ticket_meta WHERE g=? AND c=? AND u=?)",(time.time(),m.guild.id,m.channel.id,m.guild.id,m.channel.id,m.author.id))

@bot.tree.command(description='Privately list your assigned active tickets')
async def ticket_mine(i:discord.Interaction):
 if not i.guild or i.guild_id!=TARGET_GUILD_ID or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute("SELECT m.c,m.priority FROM ticket_meta m JOIN claims cl ON m.g=cl.g AND m.c=cl.c LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c WHERE m.g=? AND cl.u=? AND COALESCE(w.state,'Open')!='Resolved' ORDER BY m.opened",(i.guild_id,i.user.id)).fetchall()
 lines=[f'<#{c}> · {priority}' for c,priority in rows if i.guild.get_channel(c)]
 await i.response.send_message(embed=embed('Your assigned tickets','\n'.join(lines[:50]) or 'No assigned active tickets.'),ephemeral=True)

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_dashboard ticket_mine')

# Private operational tools; no automatic punishments or unsolicited reminders.
@bot.tree.command(description='Find tickets awaiting a staff response beyond a chosen time')
@app_commands.describe(minutes='Minimum waiting time in minutes')
async def ticket_overdue(i:discord.Interaction,minutes:app_commands.Range[int,5,10080]=30):
 if not i.guild or i.guild_id!=TARGET_GUILD_ID or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute("SELECT m.c,m.priority,COALESCE(w.updated,m.opened) FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c WHERE m.g=? AND COALESCE(w.state,'Open') IN ('Open','Waiting for staff') AND COALESCE(w.updated,m.opened)<=? ORDER BY COALESCE(w.updated,m.opened)",(i.guild_id,time.time()-minutes*60)).fetchall()
 lines=[f'<#{c}> · {priority} · <t:{int(ts)}:R>' for c,priority,ts in rows if i.guild.get_channel(c)]
 await i.response.send_message(embed=embed('Overdue tickets',f'{len(lines)} matching tickets\n'+('\n'.join(lines[:40]) or 'None.')),ephemeral=True)

@bot.tree.command(description='Show your open tickets privately')
async def my_tickets(i:discord.Interaction):
 if not i.guild or i.guild_id!=TARGET_GUILD_ID: return await i.response.send_message('Unavailable here.',ephemeral=True)
 rows=db.execute("SELECT m.c,m.kind,COALESCE(w.state,'Open') FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c WHERE m.g=? AND m.u=? ORDER BY m.opened",(i.guild_id,i.user.id)).fetchall()
 lines=[f'<#{c}> · {kind} · {state}' for c,kind,state in rows if i.guild.get_channel(c) and i.guild.get_channel(c).permissions_for(i.user).view_channel]
 await i.response.send_message(embed=embed('Your tickets','\n'.join(lines[:40]) or 'No active tickets.'),ephemeral=True)

@security_group.command(name='role_check',description='Privately inspect roles that can perform sensitive actions')
async def security_role_check(i:discord.Interaction):
 if not await owner(i): return
 lines=[]
 for role in reversed(i.guild.roles):
  p=role.permissions
  flags=[k for k in ('administrator','manage_channels','manage_roles','ban_members','kick_members','manage_webhooks') if getattr(p,k)]
  if flags: lines.append(f'<@&{role.id}> · {", ".join(flags)} · '+('Above bot' if role>=i.guild.me.top_role else 'Below bot'))
 await i.response.send_message(embed=embed('Sensitive role review','\n'.join(lines[:30]) or 'No sensitive roles found.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_overdue my_tickets')

# Staff operations: persistent handoffs and private operational reports.
db.execute('CREATE TABLE IF NOT EXISTS ticket_handoffs(g INTEGER,c INTEGER,staff INTEGER,recipient INTEGER,note TEXT,ts REAL)'); db.commit()

@bot.tree.command(description='Transfer a ticket to another staff member with a handoff note')
async def ticket_handoff(i:discord.Interaction,member:discord.Member,note:str):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 role=i.guild.get_role(int(get(i.guild_id,'staff')))
 if member.bot or not (manager(i.guild,member) or role in member.roles): return await i.response.send_message('Select a staff member.',ephemeral=True)
 if not member.permissions_in(i.channel).view_channel: return await i.response.send_message('That staff member cannot view this ticket.',ephemeral=True)
 with db:
  db.execute('INSERT OR REPLACE INTO claims VALUES(?,?,?)',(i.guild_id,i.channel_id,member.id))
  db.execute('INSERT INTO ticket_handoffs VALUES(?,?,?,?,?,?)',(i.guild_id,i.channel_id,i.user.id,member.id,note[:1000],time.time()))
 await i.response.send_message(embed=embed('Ticket transferred',f'Assigned to {member.mention}. Staff can review the handoff privately.'),allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description='Review private handoff history for this ticket')
async def ticket_handoffs(i:discord.Interaction):
 if not ticket_staff(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute('SELECT staff,recipient,note,ts FROM ticket_handoffs WHERE g=? AND c=? ORDER BY ts DESC LIMIT 10',(i.guild_id,i.channel_id)).fetchall()
 body='\n\n'.join(f'<t:{int(ts)}:R> · <@{a}> → <@{b}>\n{note[:300]}' for a,b,note,ts in rows)
 await i.response.send_message(embed=embed('Private handoff history',body or 'No handoffs recorded.'),ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description='Search active tickets belonging to a member')
async def ticket_lookup(i:discord.Interaction,member:discord.Member):
 if not i.guild or i.guild_id!=TARGET_GUILD_ID or not staff_access(i): return await i.response.send_message('Ticket staff only.',ephemeral=True)
 rows=db.execute('SELECT c,kind,priority,opened FROM ticket_meta WHERE g=? AND u=? ORDER BY opened DESC',(i.guild_id,member.id)).fetchall()
 lines=[f'<#{c}> · {kind} · {priority} · <t:{int(ts)}:R>' for c,kind,priority,ts in rows if i.guild.get_channel(c) and i.guild.get_channel(c).permissions_for(i.user).view_channel]
 await i.response.send_message(embed=embed('Member tickets','\n'.join(lines[:30]) or 'No visible active tickets.'),ephemeral=True)

@security_group.command(name='configuration_check',description='Check configured channels, roles and bot permissions privately')
async def configuration_check(i:discord.Interaction):
 if not await owner(i): return
 g=i.guild; lines=[]
 for key in ('category','staff','logs','welcome','welcome_rules','welcome_applications','welcome_tickets'):
  value=int(get(g.id,key)); obj=g.get_role(value) if key=='staff' else g.get_channel(value)
  lines.append(f'{key}: '+('OK' if obj else 'Missing or invalid'))
 for key in ('view_audit_log','kick_members','manage_channels','manage_roles','send_messages','embed_links'):
  lines.append(f'{key}: '+('OK' if getattr(g.me.guild_permissions,key) else 'MISSING'))
 await i.response.send_message(embed=embed('MobulaRGN configuration check','\n'.join(lines)),ephemeral=True)

CATEGORIES['Tickets']=(CATEGORIES['Tickets'][0],CATEGORIES['Tickets'][1]+' ticket_handoff ticket_handoffs ticket_lookup')

# Prefix moderation and missing ban command. Keep explicit permission and hierarchy checks.
def prefix_target_ok(ctx, member):
 return member.id not in (ctx.guild.owner_id, ctx.author.id, ctx.guild.me.id, MANAGER_ID) and (ctx.author.id == ctx.guild.owner_id or ctx.author.top_role > member.top_role) and ctx.guild.me.top_role > member.top_role

@bot.hybrid_command(name='ban', description='Ban a member without deleting message history')
@commands.guild_only()
@commands.has_guild_permissions(ban_members=True)
@commands.bot_has_guild_permissions(ban_members=True)
async def ban_member(ctx, member: discord.Member, *, reason: str='No reason provided'):
 if not prefix_target_ok(ctx,member): return await ctx.reply('Role hierarchy prevents this.')
 await member.ban(reason=reason[:400],delete_message_seconds=0)
 await ctx.reply('Member banned.')
 await log(ctx.guild,'Ban',f'{member.id}: {reason[:400]}')

@bot.command(name='kick')
@commands.guild_only()
@commands.has_guild_permissions(kick_members=True)
@commands.bot_has_guild_permissions(kick_members=True)
async def prefix_kick(ctx, member: discord.Member, *, reason: str='No reason provided'):
 if not prefix_target_ok(ctx,member): return await ctx.reply('Role hierarchy prevents this.')
 await member.kick(reason=reason[:400]); await ctx.reply('Member kicked.')
 await log(ctx.guild,'Kick',f'{member.id}: {reason[:400]}')

@bot.command(name='timeout')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
@commands.bot_has_guild_permissions(moderate_members=True)
async def prefix_timeout(ctx, member: discord.Member, minutes: int, *, reason: str='Moderation'):
 if not 1 <= minutes <= 1440: return await ctx.reply('Minutes must be between 1 and 1440.')
 if not prefix_target_ok(ctx,member) or member.guild_permissions.administrator: return await ctx.reply('Cannot moderate this member.')
 await member.timeout(datetime.timedelta(minutes=minutes),reason=reason[:400]); await ctx.reply('Timeout applied.')

@bot.command(name='untimeout')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
@commands.bot_has_guild_permissions(moderate_members=True)
async def prefix_untimeout(ctx, member: discord.Member):
 if not prefix_target_ok(ctx,member): return await ctx.reply('Role hierarchy prevents this.')
 await member.timeout(None,reason=f'Removed by {ctx.author.id}'); await ctx.reply('Timeout removed.')

@bot.command(name='warn')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
async def prefix_warn(ctx, member: discord.Member, *, reason: str):
 if not prefix_target_ok(ctx,member): return await ctx.reply('Role hierarchy prevents this.')
 cur=db.execute('INSERT INTO warnings(g,u,staff,reason,ts) VALUES(?,?,?,?,?)',(ctx.guild.id,member.id,ctx.author.id,reason[:1000],time.time())); db.commit()
 await ctx.reply(f'Warning recorded: case #{cur.lastrowid}.')

@bot.command(name='unwarn')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
async def prefix_unwarn(ctx, case: int):
 cur=db.execute('DELETE FROM warnings WHERE g=? AND id=?',(ctx.guild.id,case)); db.commit()
 await ctx.reply('Warning removed.' if cur.rowcount else 'Case not found.')

@bot.command(name='warnings')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
async def prefix_warnings(ctx, member: discord.Member):
 rows=db.execute('SELECT id,reason FROM warnings WHERE g=? AND u=? ORDER BY id DESC LIMIT 10',(ctx.guild.id,member.id)).fetchall()
 await ctx.reply(embed=embed('WARNING HISTORY','\n'.join(f'#{n}: {r[:250]}' for n,r in rows) or 'No warnings.'))

CATEGORIES['Moderation']=(CATEGORIES['Moderation'][0],'ban '+CATEGORIES['Moderation'][1])


import random
CHAT_PROMPTS = (
 "chat's gone quiet icl 💀", "Anyone playing Fortnite rn?",
 "What's everyone's rank this season?", "Anyone got any scrims today?",
 "How's everyone's day going?", "What's everyone's favourite game right now?",
 "Anyone got a good tournament clip to share?", "What's everyone up to today?"
)
@tasks.loop(minutes=5)
async def chat_revival():
 g=bot.get_guild(TARGET_GUILD_ID)
 if not g or get(g.id,'revival_enabled')!='1': return
 c=g.get_channel(int(get(g.id,'revival_channel','0')))
 if not isinstance(c,discord.TextChannel) or not g.me or not c.permissions_for(g.default_role).view_channel or (c.topic or '').startswith('esports:'): return
 now=time.time()
 if now-float(get(g.id,'revival_last','0'))<7200: return
 try:
  messages=[m async for m in c.history(limit=20)]
  if not messages or messages[0].author.bot: return
  if now-messages[0].created_at.timestamp()<int(get(g.id,'revival_minutes','60'))*60: return
  if not any(not m.author.bot and now-m.created_at.timestamp()<86400 for m in messages): return
  choices=[x for x in CHAT_PROMPTS if x!=get(g.id,'revival_previous','')]
  prompt=random.choice(choices)
  await c.send(prompt,allowed_mentions=discord.AllowedMentions.none())
  put(g.id,'revival_last',now); put(g.id,'revival_previous',prompt)
 except discord.HTTPException:
  logger.warning('Chat revival could not access channel %s',c.id)

@bot.hybrid_command(name='chatrevive',description='Configure occasional conversation starters')
@commands.guild_only()
@commands.has_guild_permissions(manage_guild=True)
async def chatrevive(ctx, mode:str='status', channel:discord.TextChannel=None, minutes:int=60):
 g=ctx.guild
 if g.id!=TARGET_GUILD_ID: return
 mode=mode.lower()
 if mode=='off':
  put(g.id,'revival_enabled',0); return await ctx.reply('Chat revival disabled.')
 if mode=='on':
  if not channel or not channel.permissions_for(g.default_role).view_channel or (channel.topic or '').startswith('esports:') or channel.is_nsfw(): return await ctx.reply('Choose a public, non-NSFW general chat channel.')
  if not 30<=minutes<=240: return await ctx.reply('Choose an inactivity threshold of 30–240 minutes.')
  perms=channel.permissions_for(g.me)
  if not (perms.view_channel and perms.read_message_history and perms.send_messages): return await ctx.reply('I need View Channel, Read Message History and Send Messages there.')
  put(g.id,'revival_channel',channel.id); put(g.id,'revival_minutes',minutes); put(g.id,'revival_enabled',1)
  return await ctx.reply(f'Chat revival enabled in {channel.mention} after {minutes} quiet minutes. Maximum one prompt every two hours.')
 if mode!='status': return await ctx.reply('Usage: .chatrevive on #general 60 | off | status')
 await ctx.reply(f"Chat revival: {'on' if get(g.id,'revival_enabled')=='1' else 'off'} | inactivity: {get(g.id,'revival_minutes','60')} minutes | channel ID: {get(g.id,'revival_channel','0')}")

# Additional moderation commands, available as prefix and slash commands.
@bot.hybrid_command(name='slowmode',description='Set channel slowmode in seconds')
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def mod_slowmode(ctx, seconds:int):
 if not isinstance(ctx.channel,discord.TextChannel) or not 0<=seconds<=21600: return await ctx.reply('Choose a text channel and 0–21600 seconds.')
 await ctx.channel.edit(slowmode_delay=seconds,reason=f'Slowmode by {ctx.author.id}')
 await ctx.reply(f'Slowmode set to {seconds} seconds.')
 await log(ctx.guild,'Slowmode',f'{ctx.author.id} set {ctx.channel.id} to {seconds}s')

@bot.hybrid_command(name='unban',description='Unban a user by Discord ID')
@commands.guild_only()
@commands.has_guild_permissions(ban_members=True)
@commands.bot_has_guild_permissions(ban_members=True)
async def mod_unban(ctx,user_id:str,*,reason:str='Appeal accepted'):
 if not user_id.isdecimal() or not 15<=len(user_id)<=20: return await ctx.reply('Enter a valid Discord user ID.')
 await ctx.defer()
 try: await ctx.guild.unban(discord.Object(id=int(user_id)),reason=f'{ctx.author.id}: {reason[:350]}')
 except discord.NotFound: return await ctx.reply('User is not banned.')
 await ctx.reply('User unbanned.')
 await log(ctx.guild,'Unban',f'{ctx.author.id} unbanned {user_id}: {reason[:350]}')

@bot.hybrid_command(name='nickname',description='Change or reset a member nickname')
@commands.guild_only()
@commands.has_guild_permissions(manage_nicknames=True)
@commands.bot_has_guild_permissions(manage_nicknames=True)
async def mod_nickname(ctx,member:discord.Member,*,nickname:str='reset'):
 if not prefix_target_ok(ctx,member): return await ctx.reply('Role hierarchy prevents this.')
 if len(nickname)>32: return await ctx.reply('Nickname must be at most 32 characters.')
 await member.edit(nick=None if nickname=='reset' else nickname,reason=f'Nickname by {ctx.author.id}')
 await ctx.reply('Nickname updated.')
 await log(ctx.guild,'Nickname',f'{ctx.author.id} updated {member.id}')

@bot.hybrid_command(name='warncase',description='Look up a warning case')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
async def mod_warncase(ctx,case:int):
 r=db.execute('SELECT u,staff,reason,ts FROM warnings WHERE g=? AND id=?',(ctx.guild.id,case)).fetchone()
 if not r: return await ctx.reply('Case not found.')
 await ctx.reply(embed=embed(f'Warning #{case}',f'Member: <@{r[0]}>\nStaff: <@{r[1]}>\nReason: {r[2]}\n<t:{int(r[3])}:F>'),ephemeral=True)

@bot.hybrid_command(name='bancheck',description='Check whether a user ID is banned')
@commands.guild_only()
@commands.has_guild_permissions(ban_members=True)
@commands.bot_has_guild_permissions(ban_members=True)
async def mod_bancheck(ctx,user_id:str):
 if not user_id.isdecimal() or not 15<=len(user_id)<=20: return await ctx.reply('Enter a valid Discord user ID.')
 try: entry=await ctx.guild.fetch_ban(discord.Object(id=int(user_id)))
 except discord.NotFound: return await ctx.reply('User is not banned.')
 await ctx.reply(embed=embed('Ban record',f'User ID: {user_id}\nReason: {entry.reason or "Not recorded"}'),ephemeral=True)

@bot.hybrid_command(name='modcheck',description='Check moderation permissions and member hierarchy')
@commands.guild_only()
@commands.has_guild_permissions(moderate_members=True)
async def mod_check(ctx,member:discord.Member):
 p=ctx.guild.me.guild_permissions
 await ctx.reply(embed=embed('Moderation readiness',f'Target hierarchy: {"OK" if prefix_target_ok(ctx,member) else "Protected"}\n'+ '\n'.join(f'{k}: {getattr(p,k)}' for k in ('ban_members','kick_members','moderate_members','manage_channels','manage_messages','view_audit_log'))),ephemeral=True)

CATEGORIES['Moderation']=(CATEGORIES['Moderation'][0],CATEGORIES['Moderation'][1]+' slowmode unban nickname warncase bancheck modcheck')

# Channel moderation with reversible permission changes.
db.execute('CREATE TABLE IF NOT EXISTS channel_locks(g INTEGER,c INTEGER,previous INTEGER NOT NULL,PRIMARY KEY(g,c))'); db.commit()
channel_lock_guard = asyncio.Lock()

@bot.hybrid_command(name='lock',description='Temporarily disable sending messages for the default role')
@commands.guild_only()
@commands.has_permissions(manage_channels=True,manage_roles=True)
@commands.bot_has_permissions(manage_channels=True,manage_roles=True)
async def mod_lock(ctx):
 if not isinstance(ctx.channel,discord.TextChannel): return await ctx.reply('Use this in a text channel.')
 async with channel_lock_guard:
  key=(ctx.guild.id,ctx.channel.id)
  if db.execute('SELECT 1 FROM guild_lockdown WHERE g=? AND c=?',key).fetchone(): return await ctx.reply('Emergency lockdown is active for this channel. Use .unlocklockdown first.')
  if db.execute('SELECT 1 FROM channel_locks WHERE g=? AND c=?',key).fetchone(): return await ctx.reply('Already locked by MobulaRGN.')
  role=ctx.guild.default_role; overwrite=ctx.channel.overwrites_for(role)
  previous=overwrite.send_messages
  with db: db.execute('INSERT INTO channel_locks VALUES(?,?,?)',(*key,-1 if previous is None else int(previous)))
  overwrite.send_messages=False
  try: await ctx.channel.set_permissions(role,overwrite=overwrite,reason=f'Channel lock by {ctx.author.id}')
  except discord.HTTPException:
   with db: db.execute('DELETE FROM channel_locks WHERE g=? AND c=?',key)
   raise
 await ctx.reply('Channel locked for the default role. Explicit role allows may still apply.')
 await log(ctx.guild,'Channel locked',f'{ctx.author.id} locked {ctx.channel.id}')

@bot.hybrid_command(name='unlock',description='Restore the default role permission saved by MobulaRGN')
@commands.guild_only()
@commands.has_permissions(manage_channels=True,manage_roles=True)
@commands.bot_has_permissions(manage_channels=True,manage_roles=True)
async def mod_unlock(ctx):
 if not isinstance(ctx.channel,discord.TextChannel): return await ctx.reply('Use this in a text channel.')
 async with channel_lock_guard:
  key=(ctx.guild.id,ctx.channel.id)
  if db.execute('SELECT 1 FROM guild_lockdown WHERE g=? AND c=?',key).fetchone(): return await ctx.reply('Emergency lockdown is active for this channel. Use .unlocklockdown first.')
  row=db.execute('SELECT previous FROM channel_locks WHERE g=? AND c=?',key).fetchone()
  if not row: return await ctx.reply('No saved MobulaRGN lock for this channel.')
  role=ctx.guild.default_role; overwrite=ctx.channel.overwrites_for(role)
  if overwrite.send_messages is not False: return await ctx.reply('Permission changed externally; review it before unlocking.')
  overwrite.send_messages=None if row[0]==-1 else bool(row[0])
  await ctx.channel.set_permissions(role,overwrite=None if overwrite.is_empty() else overwrite,reason=f'Channel unlock by {ctx.author.id}')
  with db: db.execute('DELETE FROM channel_locks WHERE g=? AND c=?',key)
 await ctx.reply('Original send permission restored.')
 await log(ctx.guild,'Channel unlocked',f'{ctx.author.id} unlocked {ctx.channel.id}')

@bot.hybrid_command(name='purge',aliases=['clear'],description='Remove up to 50 recent messages in this channel')
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
@commands.bot_has_permissions(manage_messages=True,read_message_history=True)
@commands.cooldown(1,30,commands.BucketType.channel)
async def mod_purge(ctx,amount:int):
 if not isinstance(ctx.channel,discord.TextChannel) or not 1<=amount<=50: return await ctx.reply('Choose 1–50 messages in a text channel.')
 await ctx.defer(ephemeral=True)
 deleted=await ctx.channel.purge(limit=amount,before=ctx.message if not ctx.interaction else None,check=lambda m:not m.pinned,reason=f'Purge by {ctx.author.id}')
 await ctx.send(f'Removed {len(deleted)} messages (pinned messages skipped).',ephemeral=True)
 await log(ctx.guild,'Message cleanup',f'{ctx.author.id} removed {len(deleted)} messages in {ctx.channel.id}')

CATEGORIES['Moderation']=(CATEGORIES['Moderation'][0],CATEGORIES['Moderation'][1]+' lock unlock purge')



# Additional quality-of-life diagnostics and member lookup commands.
@bot.hybrid_command(name='ping', description='Check MobulaRGN response latency')
@commands.guild_only()
async def ping(ctx):
    latency = round(bot.latency * 1000)
    await ctx.reply(embed=embed('MOBULARGN STATUS', f'**Gateway latency:** {latency} ms\n**Database:** {db.execute("PRAGMA quick_check").fetchone()[0]}'), mention_author=False)

@bot.hybrid_command(name='memberinfo', description='Show useful information about a server member')
@commands.guild_only()
async def memberinfo(ctx, member: discord.Member = None):
    member = member or ctx.author
    roles = [r.mention for r in reversed(member.roles) if not r.is_default()]
    role_text = ', '.join(roles[:12]) or 'No roles'
    if len(roles) > 12:
        role_text += f' and {len(roles) - 12} more'
    joined = f'<t:{int(member.joined_at.timestamp())}:R>' if member.joined_at else 'Unknown'
    created = f'<t:{int(member.created_at.timestamp())}:D>'
    e = embed('MEMBER INFORMATION', f'**User:** {member.mention}\n**ID:** `{member.id}`\n**Joined:** {joined}\n**Account created:** {created}\n**Top role:** {member.top_role.mention}\n**Roles:** {role_text}')
    e.set_thumbnail(url=member.display_avatar.url)
    await ctx.reply(embed=e, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

# Emergency lockdown: separate persistent snapshots from individual channel locks.
db.execute('CREATE TABLE IF NOT EXISTS guild_lockdown(g INTEGER,c INTEGER,previous INTEGER NOT NULL,PRIMARY KEY(g,c))'); db.commit()

async def emergency_lockdown(ctx, restore):
 if ctx.guild.id != TARGET_GUILD_ID or not manager(ctx.guild,ctx.author):
  return await ctx.reply('Only the server owner or designated manager can use emergency lockdown.')
 await ctx.defer(ephemeral=True)
 g=ctx.guild; role=g.default_role; changed=0; skipped=0; failed=0
 async with channel_lock_guard:
  if restore:
   rows=db.execute('SELECT c,previous FROM guild_lockdown WHERE g=?',(g.id,)).fetchall()
   for cid,previous in rows:
    c=g.get_channel(cid)
    if c is None:
     with db: db.execute('DELETE FROM guild_lockdown WHERE g=? AND c=?',(g.id,cid))
     skipped+=1; continue
    ow=c.overwrites_for(role)
    if ow.send_messages is not False:
     skipped+=1; continue
    ow.send_messages=None if previous==-1 else bool(previous)
    try: await c.set_permissions(role,overwrite=None if ow.is_empty() else ow,reason=f'Emergency unlock by {ctx.author.id}')
    except discord.HTTPException: failed+=1; continue
    with db: db.execute('DELETE FROM guild_lockdown WHERE g=? AND c=?',(g.id,cid))
    changed+=1
  else:
   for c in g.text_channels:
    if not c.permissions_for(role).view_channel or db.execute('SELECT 1 FROM ticket_meta WHERE g=? AND c=?',(g.id,c.id)).fetchone(): continue
    if db.execute('SELECT 1 FROM channel_locks WHERE g=? AND c=?',(g.id,c.id)).fetchone() or db.execute('SELECT 1 FROM guild_lockdown WHERE g=? AND c=?',(g.id,c.id)).fetchone(): skipped+=1; continue
    ow=c.overwrites_for(role); previous=ow.send_messages
    if previous is False: skipped+=1; continue
    with db: db.execute('INSERT INTO guild_lockdown VALUES(?,?,?)',(g.id,c.id,-1 if previous is None else int(previous)))
    ow.send_messages=False
    try: await c.set_permissions(role,overwrite=ow,reason=f'Emergency lockdown by {ctx.author.id}')
    except discord.HTTPException:
     failed+=1
     with db: db.execute('DELETE FROM guild_lockdown WHERE g=? AND c=?',(g.id,c.id))
     continue
    changed+=1
 title='Emergency unlock' if restore else 'Emergency lockdown'
 result=f'{title}: {changed} changed, {skipped} skipped, {failed} failed. Explicit role allows may override default-role restrictions.'
 await ctx.send(result,ephemeral=True)
 await log(g,title,f'By {ctx.author.id}: {result}')

@bot.hybrid_command(name='lockdown',description='Emergency lockdown of public text channels')
@commands.guild_only()
async def mod_lockdown(ctx):
 await emergency_lockdown(ctx,False)

@bot.hybrid_command(name='unlocklockdown',description='Restore saved emergency lockdown permissions')
@commands.guild_only()
async def mod_unlocklockdown(ctx):
 await emergency_lockdown(ctx,True)

CATEGORIES['Moderation']=(CATEGORIES['Moderation'][0],CATEGORIES['Moderation'][1]+' lockdown unlocklockdown')

# Community utility commands added in the MobulaRGN reliability pass.
@bot.hybrid_command(name='membercount', description='Show the current server member count')
@commands.guild_only()
async def membercount(ctx):
    g = ctx.guild
    humans = sum(not m.bot for m in g.members) if g.chunked else None
    bots = sum(m.bot for m in g.members) if g.chunked else None
    body = f'**Total members:** {g.member_count or len(g.members):,}'
    if humans is not None:
        body += f'\n**People:** {humans:,}\n**Bots:** {bots:,}'
    await ctx.reply(embed=embed('SERVER MEMBERS', body), mention_author=False)

@bot.hybrid_command(name='serverinfo', description='Show useful information about this server')
@commands.guild_only()
async def serverinfo(ctx):
    g = ctx.guild
    e = embed('SERVER INFORMATION', f'**Name:** {g.name}\n**ID:** `{g.id}`\n**Owner:** <@{g.owner_id}>\n**Members:** {g.member_count or len(g.members):,}\n**Channels:** {len(g.channels)}\n**Roles:** {len(g.roles)}\n**Created:** <t:{int(g.created_at.timestamp())}:D>')
    if g.icon:
        e.set_thumbnail(url=g.icon.url)
    await ctx.reply(embed=e, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

@bot.hybrid_command(name='avatar', description='Show a member avatar')
@commands.guild_only()
async def avatar(ctx, member: discord.Member = None):
    member = member or ctx.author
    e = embed(f'{member.display_name} · AVATAR', f'[Open full-size avatar]({member.display_avatar.url})')
    e.set_image(url=member.display_avatar.url)
    await ctx.reply(embed=e, mention_author=False)

@bot.hybrid_command(name='poll', description='Create a simple yes/no community poll')
@commands.guild_only()
@commands.has_guild_permissions(manage_messages=True)
@commands.bot_has_guild_permissions(add_reactions=True, read_message_history=True)
@commands.cooldown(2, 60, commands.BucketType.user)
async def poll(ctx, *, question: app_commands.Range[str, 1, 240]):
    # Standard reactions work across Discord clients without custom emoji setup.
    e = embed('COMMUNITY POLL', f'**{discord.utils.escape_markdown(question)}**\n\n👍 Yes · 👎 No')
    message = await ctx.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
    await message.add_reaction('👍')
    await message.add_reaction('👎')

if __name__=='__main__':
 logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO').upper(),format='%(asctime)s %(levelname)s %(name)s: %(message)s')
 token=os.getenv('DISCORD_TOKEN','').strip()
 if not token:
  raise SystemExit('DISCORD_TOKEN is missing. Add your Discord bot token in Railway Variables.')
 bot.run(token)
