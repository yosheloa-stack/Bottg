"""Banir/desbanir no grupo (Yosh 02/01): mocks, sem rede, sem ban real."""
import pathlib
import sys, types, asyncio
from types import SimpleNamespace as NS

# --- stubs aiogram ---
aiogram = types.ModuleType("aiogram")
class Router:
    def __init__(self, name=None): self.name=name
    def message(self, *a, **k):
        return lambda f: f
    def callback_query(self, *a, **k):
        return lambda f: f
class _F:
    def __getattr__(self, n): return _F()
    def __call__(self, *a, **k): return _F()
    def __eq__(self, o): return _F()
    def startswith(self, s): return _F()
    def regexp(self, s): return _F()
aiogram.Bot=object; aiogram.F=_F(); aiogram.Router=Router
sys.modules["aiogram"]=aiogram
filters=types.ModuleType("aiogram.filters")
class Command:
    def __init__(self,*a): self.cmds=a
filters.Command=Command; sys.modules["aiogram.filters"]=filters
fsm=types.ModuleType("aiogram.fsm"); fsmc=types.ModuleType("aiogram.fsm.context")
fsmc.FSMContext=object; sys.modules["aiogram.fsm"]=fsm; sys.modules["aiogram.fsm.context"]=fsmc
typesm=types.ModuleType("aiogram.types")
class IKB:
    def __init__(self,text=None,callback_data=None): self.text=text; self.callback_data=callback_data
class IKM:
    def __init__(self,inline_keyboard=None): self.inline_keyboard=inline_keyboard
typesm.CallbackQuery=object; typesm.ForceReply=object; typesm.Message=object
typesm.InlineKeyboardButton=IKB; typesm.InlineKeyboardMarkup=IKM
sys.modules["aiogram.types"]=typesm

# --- stubs app.* ---
def mod(name, **attrs):
    m=types.ModuleType(name)
    for k,v in attrs.items(): setattr(m,k,v)
    sys.modules[name]=m; return m
mod("app"); mod("app.catalog", resolve_product=None, resolve_products=None)
mod("app.config", DIAMOND_PACKS={}, Config=object)
mod("app.database", Database=object)
async def resolve_owner_id(message, bot, config):
    if message.from_user and message.from_user.id in config.admin_ids:
        return int(message.from_user.id)
    return None
mod("app.owner_auth", resolve_owner_id=resolve_owner_id)
mod("app.keyboards"); mod("app.keyboards.inline", back_home=lambda: None)
mod("app.services")
for n,cls in [("autolike","AutoLikeApi"),("autosystem_likes","AutoSystemLikesApi"),
              ("ffhub_shop","FFHubShopApi"),("hublike","HublikeApi"),
              ("likes","LikesApi"),("passe","PasseApi")]:
    mod(f"app.services.{n}", **{cls: object})
mod("app.services.kasane_products", TIPOS={}, KasaneProductsApi=object, KasaneUnavailable=Exception)
mod("app.services.payments", MercadoPagoGateway=object)
mod("app.services.support_ai", SquareCloudAI=object)
mod("app.produtos_loja", CAT_OFF_PREFIX="", OFF_PREFIX="", PRICE_PREFIX="",
    price_cents_for=None, set_dima_price=None)
mod("app.states", AdminBroadcast=NS(waiting_message="x"), AdminPrice=object,
    AdminStock=object, OwnerSetting=object)
mod("app.ui", edit_screen=None)
mod("app.utils", format_price=None)

import importlib.util
spec=importlib.util.spec_from_file_location("admin", str(pathlib.Path(__file__).resolve().parents[1] / "app/handlers/admin.py"))
admin=importlib.util.module_from_spec(spec); spec.loader.exec_module(admin)

OWNER=111; ADMIN=222; USER=333; TARGET=444
config=NS(admin_ids={OWNER})

class FakeBot:
    def __init__(self):
        self.members={OWNER:"creator",ADMIN:"administrator",USER:"member",TARGET:"member",999:"administrator"}
        self.banned=[]; self.unbanned=[]; self.sent=[]
    async def get_me(self): return NS(id=999, full_name="Bottg", username="bottg")
    async def get_chat_member(self, chat_id, user_id):
        if user_id==999 and chat_id==-1003:
            return NS(status="member", can_restrict_members=False)
        return NS(status=self.members.get(user_id,"member"),
                  can_restrict_members=(user_id==999))
    async def get_chat(self, ref):
        if isinstance(ref,int):
            return NS(id=ref,type="supergroup",title=f"Grupo {ref}")
        assert ref=="@alvo"; return NS(id=TARGET,type="private",full_name="Alvo",username="alvo")
    async def ban_chat_member(self, chat_id, user_id): self.banned.append((chat_id,user_id))
    async def unban_chat_member(self, chat_id, user_id, only_if_banned=False):
        self.unbanned.append((chat_id,user_id,only_if_banned))
    async def send_message(self, chat_id, text): self.sent.append((chat_id,text))

class FakeMsg:
    def __init__(self, text, from_id, chat_type="supergroup", reply=None):
        self.text=text; self.from_user=NS(id=from_id,full_name="Quem",username="quem")
        self.chat=NS(id=from_id if chat_type=="private" else -1001,
                     type=chat_type,title="Grupo Teste")
        self.reply_to_message=reply; self.entities=[]; self.answers=[]
    async def answer(self, text, reply_markup=None):
        self.answers.append((text,reply_markup)); return self

def token_of(msg):
    kb=msg.answers[-1][1].inline_keyboard[0]
    return kb[0].callback_data.split(":")[-1]

class FakeQuery:
    def __init__(self, data, from_id):
        self.data=data; self.from_user=NS(id=from_id); self.edits=[]; self.answered=[]
        q=self
        self.message=NS(edit_text=lambda t: q._edit(t))
    async def _edit(self,t): self.edits.append(t)
    async def answer(self, text=None, show_alert=False): self.answered.append(text)

async def main():
    bot=FakeBot(); ok=0
    # 1 membro comum negado
    m=FakeMsg("/banir 444 spam", USER); await admin.cmd_banir(m,bot,config)
    assert "Só o dono" in m.answers[-1][0] and not admin._BAN_PENDING; ok+=1
    # 2 admin do grupo por resposta + confirmação
    reply=NS(from_user=NS(id=TARGET,full_name="Alvo",username="alvo"))
    m=FakeMsg("/banir spam", ADMIN, reply=reply); await admin.cmd_banir(m,bot,config)
    tok=token_of(m); assert "Banir do grupo?" in m.answers[-1][0]
    q=FakeQuery(f"banmod:ok:{tok}", USER); await admin.cb_moderacao(q,bot,config)
    assert not bot.banned  # outro não confirma
    q=FakeQuery(f"banmod:ok:{tok}", ADMIN); await admin.cb_moderacao(q,bot,config)
    assert bot.banned==[(-1001,TARGET)] and bot.sent and bot.sent[0][0]==OWNER
    assert "spam" in bot.sent[0][1]; ok+=1
    # 3 desbanir por ID + cancelar
    m=FakeMsg("/desbanir 444", OWNER); await admin.cmd_desbanir(m,bot,config)
    tok=token_of(m)
    q=FakeQuery(f"banmod:no:{tok}", OWNER); await admin.cb_moderacao(q,bot,config)
    assert not bot.unbanned; ok+=1
    # 4 desbanir por @username confirmando
    m=FakeMsg("/desbanir @alvo", ADMIN); await admin.cmd_desbanir(m,bot,config)
    tok=token_of(m)
    q=FakeQuery(f"banmod:ok:{tok}", ADMIN); await admin.cb_moderacao(q,bot,config)
    assert bot.unbanned==[(-1001,TARGET,True)]; ok+=1
    # 5 proteções: dono e admin do grupo
    m=FakeMsg(f"/banir {OWNER}", ADMIN); await admin.cmd_banir(m,bot,config)
    assert "Dono do bot" in m.answers[-1][0]
    m=FakeMsg(f"/banir {ADMIN}", OWNER); await admin.cmd_banir(m,bot,config)
    assert "Administrador do grupo" in m.answers[-1][0]; ok+=1
    # 6 PV não-dono recusado
    class FakeDB:
        async def list_bot_groups(self, active_only=True):
            return [{"chat_id":-1001,"title":"Grupo Um"},
                    {"chat_id":-1002,"title":"Grupo Dois"},
                    {"chat_id":-1003,"title":"Grupo Sem Admin"}]
    db=FakeDB()
    m=FakeMsg("/banir 444", USER, chat_type="private")
    await admin.cmd_banir(m,bot,config,db)
    assert "Só o dono" in m.answers[-1][0] and not admin._BAN_PENDING; ok+=1
    # 7 PV dono: remove de TODOS os grupos onde bot é admin, sem aviso
    bot.banned.clear(); bot.sent.clear()
    m=FakeMsg("/banir @alvo spam", OWNER, chat_type="private")
    await admin.cmd_banir(m,bot,config,db)
    assert "TODOS os grupos" in m.answers[-1][0]
    assert "Grupo Um" in m.answers[-1][0] and "Grupo Dois" in m.answers[-1][0]
    assert "Sem Admin" not in m.answers[-1][0]
    tok=token_of(m)
    q=FakeQuery(f"banmod:ok:{tok}", OWNER); await admin.cb_moderacao(q,bot,config)
    assert sorted(bot.banned)==[(-1002,TARGET),(-1001,TARGET)], bot.banned
    assert "2/2" in q.edits[-1] and bot.sent and bot.sent[0][0]==OWNER; ok+=1
    # 8 PV dono: ID_GRUPO + user = só aquele grupo; cancelar não executa
    bot.banned.clear()
    m=FakeMsg("/banir -1002 444 flood", OWNER, chat_type="private")
    await admin.cmd_banir(m,bot,config,db)
    tok=token_of(m)
    q=FakeQuery(f"banmod:no:{tok}", OWNER); await admin.cb_moderacao(q,bot,config)
    assert not bot.banned; ok+=1
    # 9 PV desbanir todos
    bot.unbanned.clear()
    m=FakeMsg("/desbanir 444", OWNER, chat_type="private")
    await admin.cmd_desbanir(m,bot,config,db)
    tok=token_of(m)
    q=FakeQuery(f"banmod:ok:{tok}", OWNER); await admin.cb_moderacao(q,bot,config)
    assert sorted(bot.unbanned)==[(-1002,TARGET,True),(-1001,TARGET,True)]; ok+=1
    print(f"OK {ok}/9 cenários; banned={bot.banned} unbanned={bot.unbanned} logs_dono={len(bot.sent)}")

asyncio.run(main())
