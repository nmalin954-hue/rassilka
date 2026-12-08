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
DB.commit()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')

def get(k, default=None):
    row = DB.execute('SELECT value FROM settings WHERE key=?',(k,)).fetchone()
    return json.loads(row[0]) if row else default

def put(k,v):
    DB.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(k,json.dumps(v)))
    DB.commit()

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
mode=None

def menu(chat):
    send(chat,'AutoMail Bot\nГрупп подключено: '+str(DB.execute('SELECT count(*) FROM groups WHERE enabled=1').fetchone()[0])+'\nИнтервал: '+str(get('interval',60))+' мин.\nРассылка: '+('активна' if get('active',False) else 'остановлена'),reply_markup=MENU)

def publish(chat):
    post=get('post')
    if not post: raise RuntimeError('Нет поста')
    params={'chat_id':chat}
    if post['type']=='text': api('sendMessage',**params,text=post['text'])
    else: api('send'+post['type'].capitalize(),**params,**{post['type']:post['file_id']},caption=post['caption'])

def handle(update):
    global mode
    if 'my_chat_member' in update:
        m=update['my_chat_member']; status=m['new_chat_member']['status']
        if status in ('left','kicked'):
            DB.execute('DELETE FROM groups WHERE id=?',(m['chat']['id'],)); DB.commit()
        return
    if 'callback_query' in update:
        q=update['callback_query']; m=q.get('message',{}); c=m.get('chat',{}); a=q['data']
        api('answerCallbackQuery',callback_query_id=q['id'])
        if q['from']['id']!=OWNER or c.get('type')!='private': return
        chat=c['id']; mode=None
        if a=='draft': mode='draft'; send(chat,'Отправь текст, одно фото или одно видео. Текущая рассылка будет остановлена при сохранении.')
        elif a=='interval': mode='interval'; send(chat,'Введи интервал в минутах (от 30 до 10080).')
        elif a=='groups':
            rows=DB.execute('SELECT id,title,enabled FROM groups ORDER BY title').fetchall()
            send(chat,'В группе администратор должен написать /connect. Отключение — /disconnect. Нажми на группу для включения или выключения.',reply_markup={'inline_keyboard':[[{'text':('✅ ' if e else '⏸ ')+t[:45],'callback_data':f'toggle:{i}'}] for i,t,e in rows[:50]]+[[{'text':'Назад','callback_data':'menu'}]]})
        elif a.startswith('toggle:'):
            DB.execute('UPDATE groups SET enabled=1-enabled WHERE id=?',(int(a.split(':')[1]),)); DB.commit(); menu(chat)
        elif a=='preview':
            if get('post'): publish(chat)
            else: send(chat,'Сначала создай пост.')
        elif a=='confirm':
            if not get('post'): send(chat,'Сначала создай пост.'); return
            if not DB.execute('SELECT 1 FROM groups WHERE enabled=1').fetchone(): send(chat,'Нет подключенных групп.'); return
            send(chat,'Подтверди запуск в разрешённых группах. Первый пост будет отправлен сразу.',reply_markup={'inline_keyboard':[[{'text':'Подтвердить','callback_data':'run'},{'text':'Отмена','callback_data':'menu'}]]})
        elif a=='run':
            if get('active',False): send(chat,'Уже запущено.'); return
            put('active',True); put('next',time.time()); menu(chat)
        elif a=='stop': put('active',False); menu(chat)
        elif a=='stats': send(chat,f"Успешно: {get('sent',0)}\nОшибок: {get('errors',0)}"); menu(chat)
        elif a=='menu': menu(chat)
        return
    m=update.get('message');
    if not m: return
    c=m['chat']; chat=c['id']; user=m.get('from',{}).get('id'); text=m.get('text',''); cmd=text.split()[0].split('@')[0] if text else ''
    if c['type'] in ('group','supergroup'):
        if cmd in ('/connect','/disconnect') and admin(chat,user):
            if cmd=='/connect':
                DB.execute('INSERT OR REPLACE INTO groups VALUES (?,?,1)',(chat,c.get('title','Группа'))); DB.commit(); send(chat,'Рассылка разрешена администратором. /disconnect — отключить.')
            else:
                DB.execute('DELETE FROM groups WHERE id=?',(chat,)); DB.commit(); send(chat,'Рассылка отключена.')
        elif cmd=='/start' and 'connect' in text: send(chat,'Для разрешения рассылки администратор группы должен отправить /connect. Для отключения — /disconnect.')
        return
    if c['type']!='private' or user!=OWNER: return
    if cmd in ('/start','/menu','/cancel'): mode=None; menu(chat); return
    if mode=='interval':
        try: n=int(text); assert 30<=n<=10080
        except (ValueError,AssertionError): send(chat,'Введи число от 30 до 10080.'); return
        put('interval',n); put('next',time.time()+n*60); mode=None; menu(chat)
    elif mode=='draft':
        if m.get('photo'): post={'type':'photo','file_id':m['photo'][-1]['file_id'],'caption':m.get('caption','')}
        elif m.get('video'): post={'type':'video','file_id':m['video']['file_id'],'caption':m.get('caption','')}
        elif text: post={'type':'text','text':text}
        else: send(chat,'Поддерживаются текст, фото и видео.'); return
        put('active',False); put('post',post); mode=None; send(chat,'Пост сохранён.'); menu(chat)
    else: menu(chat)

def tick():
    if not get('active',False) or time.time()<get('next',0): return
    put('next',time.time()+get('interval',60)*60)
    for (chat,) in DB.execute('SELECT id FROM groups WHERE enabled=1').fetchall():
        try:
            publish(chat); put('sent',get('sent',0)+1)
        except Exception as exc:
            put('errors',get('errors',0)+1); logging.warning('Publication failed: %s',type(exc).__name__)
        time.sleep(2)

if __name__=='__main__':
    offset=get('offset',0)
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
                offset=u['update_id']+1; put('offset',offset)
            tick()
        except Exception as exc:
            logging.warning('Polling failed: %s', str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__); time.sleep(5)
