import os, json, time, urllib.request, urllib.error, sqlite3, logging

from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
TOKEN = (os.getenv('BOT_TOKEN') or '9285465886:AAGnT2xFxp0mOidJazGINnX42Em3XjxHBxM').strip()
owner_raw = (os.getenv('ADMIN_ID') or '8565157938').strip()
if not TOKEN or ':' not in TOKEN:
    raise SystemExit('Configuration error: set BOT_TOKEN in server environment variables.')
if not owner_raw.isdecimal() or int(owner_raw) <= 0:
    raise SystemExit('Configuration error: ADMIN_ID must be your numeric Telegram user ID.')
OWNER = int(owner_raw)
db_path = os.getenv('DB_PATH') or os.path.join(os.getenv('RAILWAY_VOLUME_MOUNT_PATH') or os.getenv('DATA_DIR', '.'), 'data.sqlite3')
os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
DB = sqlite3.connect(db_path)
DB.execute('CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, title TEXT NOT NULL, enabled INTEGER DEFAULT 1)')
DB.execute('CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
with DB:
    DB.execute("CREATE TABLE IF NOT EXISTS user_groups (user_id INTEGER, id INTEGER, title TEXT NOT NULL, enabled INTEGER DEFAULT 1, PRIMARY KEY(user_id,id))")
    DB.execute("CREATE TABLE IF NOT EXISTS preferences (user_id INTEGER, key TEXT, value TEXT NOT NULL, PRIMARY KEY(user_id,key))")
    if DB.execute("SELECT 1 FROM settings WHERE key='multi_migrated'").fetchone() is None:
        DB.execute("INSERT INTO user_groups SELECT ?,id,title,enabled FROM groups", (OWNER,))
        DB.execute("INSERT INTO preferences SELECT ?,key,value FROM settings WHERE key!='offset'", (OWNER,))
        DB.execute("INSERT INTO settings VALUES ('multi_migrated','true')")


class Account:
    def __init__(self, user):
        self.user = user

    def get(self, key, default=None):
        row = DB.execute('SELECT value FROM preferences WHERE user_id=? AND key=?', (self.user, key)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with DB:
            DB.execute('INSERT OR REPLACE INTO preferences VALUES (?,?,?)', (self.user, key, json.dumps(value)))

    def group_count(self):
        return DB.execute('SELECT count(*) FROM user_groups WHERE user_id=? AND enabled=1', (self.user,)).fetchone()[0]


def api(method, **params):
    try:
        req = urllib.request.Request('https://api.telegram.org/bot'+TOKEN+'/'+method, json.dumps(params).encode(), {'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=40) as response:
            data=json.load(response)
    except urllib.error.HTTPError as exc:
        try: data=json.loads(exc.read())
        except Exception: data={}
        if exc.code==429:
            time.sleep(min(60, data.get('parameters',{}).get('retry_after',5)))
        raise RuntimeError('Telegram HTTP '+str(exc.code)) from None
    if not data.get('ok'): raise RuntimeError('Telegram API error')
    return data['result']

def send(chat,text,**kw): return api('sendMessage',chat_id=chat,text=text,**kw)

def admin(chat,user):
    try: return api('getChatMember',chat_id=chat,user_id=user)['status'] in ('creator','administrator')
    except Exception: return False

def initialize():
    delay = 2
    while True:
        try:
            me = api('getMe')
            api('deleteWebhook', drop_pending_updates=False)
            return me
        except RuntimeError as exc:
            if str(exc) in ('Telegram HTTP 401', 'Telegram HTTP 404'):
                raise SystemExit('Invalid BOT_TOKEN. Set a valid token from BotFather.') from None
            logging.warning('Telegram initialization failed: %s; retrying in %s seconds', str(exc), delay)
        except (OSError, HTTPException, ValueError) as exc:
            logging.warning('Network initialization failed: %s; retrying in %s seconds', type(exc).__name__, delay)
        time.sleep(delay)
        delay = min(delay * 2, 60)

ME=initialize()
USERNAME=ME['username']
MENU={'inline_keyboard':[[{'text':'➕ Добавить в группу','url':f'https://t.me/{USERNAME}?startgroup=connect'}],[{'text':'📝 Создать пост','callback_data':'draft'},{'text':'👥 Группы','callback_data':'groups'}],[{'text':'⏰ Интервал','callback_data':'interval'},{'text':'👁 Предпросмотр','callback_data':'preview'}],[{'text':'▶ Запустить','callback_data':'confirm'},{'text':'⏹ Остановить','callback_data':'stop'}],[{'text':'📊 Статистика','callback_data':'stats'}]]}

def menu(chat):
    account = Account(chat)
    send(chat,'AutoMail Bot\nГрупп подключено: '+str(account.group_count())+'\nИнтервал: '+str(account.get('interval',60))+' мин.\nРассылка: '+('активна' if account.get('active',False) else 'остановлена'),reply_markup=MENU)

def publish(account, chat):
    post=account.get('post')
    if not post: raise RuntimeError('Нет поста')
    params={'chat_id':chat}
    if post['type']=='text': api('sendMessage',**params,text=post['text'])
    else: api('send'+post['type'].capitalize(),**params,**{post['type']:post['file_id']},caption=post['caption'])

def handle(update):
    if 'my_chat_member' in update:
        m=update['my_chat_member']; status=m['new_chat_member']['status']
        if status in ('left','kicked'):
            DB.execute('DELETE FROM user_groups WHERE id=?',(m['chat']['id'],)); DB.commit()
        return
    if 'callback_query' in update:
        q=update['callback_query']; m=q.get('message',{}); c=m.get('chat',{}); a=q['data']
        api('answerCallbackQuery',callback_query_id=q['id'])
        if q['from']['id']!=c.get('id') or c.get('type')!='private': return
        chat=c['id']; account=Account(chat); account.put('mode', None)
        if a=='draft': account.put('mode', 'draft'); send(chat,'Отправь текст, одно фото или одно видео. Текущая рассылка будет остановлена при сохранении.')
        elif a=='interval': account.put('mode', 'interval'); send(chat,'Введи интервал в минутах (от 1 до 10080).')
        elif a=='groups':
            rows=DB.execute('SELECT id,title,enabled FROM user_groups WHERE user_id=? ORDER BY title',(chat,)).fetchall()
            send(chat,f'Для подключения попроси администратора группы отправить /connect {chat}. Отключение — /disconnect {chat}. Нажми на группу для включения или выключения.',reply_markup={'inline_keyboard':[[{'text':('✅ ' if e else '⏸ ')+t[:45],'callback_data':f'toggle:{i}'}] for i,t,e in rows[:50]]+[[{'text':'Назад','callback_data':'menu'}]]})
        elif a.startswith('toggle:'):
            DB.execute('UPDATE user_groups SET enabled=1-enabled WHERE user_id=? AND id=?',(chat, int(a.split(':')[1]))); DB.commit(); menu(chat)
        elif a=='preview':
            if account.get('post'): publish(account, chat)
            else: send(chat,'Сначала создай пост.')
        elif a=='confirm':
            if not account.get('post'): send(chat,'Сначала создай пост.'); return
            if not account.group_count(): send(chat,'Нет подключенных групп.'); return
            send(chat,'Подтверди запуск в разрешённых группах. Первый пост будет отправлен сразу.',reply_markup={'inline_keyboard':[[{'text':'Подтвердить','callback_data':'run'},{'text':'Отмена','callback_data':'menu'}]]})
        elif a=='run':
            if not account.get('post') or not account.group_count(): menu(chat); return
            if account.get('active',False): send(chat,'Уже запущено.'); return
            account.put('active',True); account.put('next',time.time()); menu(chat)
        elif a=='stop': account.put('active',False); menu(chat)
        elif a=='stats': send(chat,f"Успешно: {account.get('sent',0)}\nОшибок: {account.get('errors',0)}"); menu(chat)
        elif a=='menu': menu(chat)
        return
    m=update.get('message');
    if not m: return
    c = m['chat']
    chat = c['id']
    user = m.get('from', {}).get('id')
    text = m.get('text', '')
    words = text.split()
    cmd, _, target_bot = (words[0] if words else '').partition('@')
    if target_bot and target_bot.lower() != USERNAME.lower():
        return
    if c['type'] in ('group','supergroup'):
        if cmd == '/start' and words[1:] == ['connect']:
            send(chat, 'Администратор может подключить свою рассылку командой /connect или чужую командой /connect ID.')
        if cmd not in ('/connect','/disconnect'):
            return
        if m.get('sender_chat') or not user or not admin(chat,user):
            send(chat, 'Команду должен отправить администратор со своего личного аккаунта.')
            return
        target = user
        if len(words) > 1:
            if len(words) != 2 or not words[1].isascii() or not words[1].isdigit() or len(words[1]) > 16 or int(words[1]) == 0:
                send(chat, 'Укажи числовой Telegram ID пользователя.')
                return
            target = int(words[1])
        if cmd == '/connect':
            with DB:
                DB.execute('INSERT OR REPLACE INTO user_groups VALUES (?,?,?,1)', (target,chat,c.get('title','Группа')))
            send(chat, f'Разрешена рассылка пользователя {target}. Отозвать разрешение: /disconnect {target}')
        else:
            with DB:
                if len(words) == 1:
                    DB.execute('DELETE FROM user_groups WHERE id=?', (chat,))
                else:
                    DB.execute('DELETE FROM user_groups WHERE id=? AND user_id=?', (chat,target))
            send(chat, 'Разрешение на рассылку отозвано.')
        return
    if c['type'] != 'private' or user != chat:
        return
    account = Account(user)
    mode = account.get('mode')
    if cmd in ('/start','/menu','/cancel'): account.put('mode', None); menu(chat); return
    if mode=='interval':
        try:
            n = int(text)
        except ValueError:
            n = 0
        if not 1 <= n <= 10080:
            send(chat, 'Введи целое число от 1 до 10080.')
            return
        account.put('interval',n); account.put('next',time.time()+n*60); account.put('mode', None); menu(chat)
    elif mode=='draft':
        if m.get('photo'): post={'type':'photo','file_id':m['photo'][-1]['file_id'],'caption':m.get('caption','')}
        elif m.get('video'): post={'type':'video','file_id':m['video']['file_id'],'caption':m.get('caption','')}
        elif text: post={'type':'text','text':text}
        else: send(chat,'Поддерживаются текст, фото и видео.'); return
        account.put('active',False); account.put('post',post); account.put('mode', None); send(chat,'Пост сохранён.'); menu(chat)
    else: menu(chat)

def tick():
    users = DB.execute("SELECT user_id FROM preferences WHERE key='active' AND value='true'").fetchall()
    for (user,) in users:
        account = Account(user)
        if time.time() < account.get('next', 0):
            continue
        account.put('next', time.time() + account.get('interval', 60) * 60)
        groups = DB.execute('SELECT id FROM user_groups WHERE user_id=? AND enabled=1', (user,)).fetchall()
        for (chat,) in groups:
            try:
                publish(account, chat)
                account.put('sent', account.get('sent', 0) + 1)
            except Exception as exc:
                account.put('errors', account.get('errors', 0) + 1)
                logging.warning('Publication failed: %s',type(exc).__name__)
            time.sleep(2)

if __name__=='__main__':
    row = DB.execute("SELECT value FROM settings WHERE key='offset'").fetchone()
    offset = int(row[0]) if row else 0
    port = os.getenv('PORT')
    if port:
        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path in ('/', '/health') else 404)
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('0.0.0.0', int(port)), HealthHandler)
        Thread(target=server.serve_forever, daemon=True).start()
    logging.info('Bot started')
    while True:
        try:
            for u in api('getUpdates',offset=offset,timeout=5,allowed_updates=['message','callback_query','my_chat_member']):
                try: handle(u)
                except Exception as exc: logging.warning('Update failed: %s',type(exc).__name__)
                offset=u['update_id']+1
                with DB:
                    DB.execute("INSERT OR REPLACE INTO settings VALUES ('offset',?)", (str(offset),))
            tick()
        except Exception as exc:
            logging.warning('Polling failed: %s', str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__); time.sleep(5)
