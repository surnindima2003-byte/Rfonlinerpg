"""Тексты бота на 6 языках игры (ru, en, uk, es, tr, pt) и выбор языка игрока.

Язык — тот, что выбран в игре: он приходит с каждым сохранением (webserver.api_save → remember) и хранится в
bot_notify.lang. Пока игрок не играл — язык из Telegram, по тем же правилам, что и в игре: ru/be/kk → русский,
язык игры → он сам, остальные → английский. Названия событий — как в переводах игры (I18N в game.html)."""
import logging

log = logging.getLogger("botlang")

LANGS = ("ru", "en", "uk", "es", "tr", "pt")
DEFAULT = "ru"

TEXTS = {
    "play": {"ru": "🎮 Играть", "en": "🎮 Play", "uk": "🎮 Грати", "es": "🎮 Jugar", "tr": "🎮 Oyna", "pt": "🎮 Jogar"},
    "menu_play": {"ru": "Играть", "en": "Play", "uk": "Грати", "es": "Jugar", "tr": "Oyna", "pt": "Jogar"},
    "ref_ok": {
        "ru": "🤝 Ты пришёл по приглашению друга. Удачной охоты, пилот!",
        "en": "🤝 You came on a friend's invitation. Good hunting, pilot!",
        "uk": "🤝 Ти прийшов за запрошенням друга. Вдалого полювання, пілоте!",
        "es": "🤝 Llegaste por invitación de un amigo. ¡Buena caza, piloto!",
        "tr": "🤝 Bir arkadaşının davetiyle geldin. İyi avlar, pilot!",
        "pt": "🤝 Você veio pelo convite de um amigo. Boa caçada, piloto!"},
    "hello_new": {
        "ru": "Добро пожаловать в MetalWar — мир боевых роботов!",
        "en": "Welcome to MetalWar — a world of battle robots!",
        "uk": "Ласкаво просимо до MetalWar — світу бойових роботів!",
        "es": "¡Bienvenido a MetalWar, un mundo de robots de combate!",
        "tr": "MetalWar'a hoş geldin — savaş robotları dünyası!",
        "pt": "Bem-vindo ao MetalWar — um mundo de robôs de combate!"},
    "hello_back": {"ru": "С возвращением, {nick}!", "en": "Welcome back, {nick}!", "uk": "З поверненням, {nick}!",
                   "es": "¡Bienvenido de nuevo, {nick}!", "tr": "Tekrar hoş geldin, {nick}!", "pt": "Bem-vindo de volta, {nick}!"},
    "start_body": {
        "ru": "Жми «Играть» — робот ждёт в ангаре.\nЗа 30 минут до мирового босса и «Кровавой башни» пришлю напоминание.",
        "en": "Tap «Play» — your robot is waiting in the hangar.\nI'll remind you 30 minutes before the World boss and the «Blood Tower».",
        "uk": "Тисни «Грати» — робот чекає в ангарі.\nЗа 30 хвилин до світового боса і «Кривавої вежі» надішлю нагадування.",
        "es": "Pulsa «Jugar»: tu robot te espera en el hangar.\nTe avisaré 30 minutos antes del jefe mundial y de la «Torre de Sangre».",
        "tr": "«Oyna» düğmesine dokun — robotun hangarda bekliyor.\nDünya patronu ve «Kan Kulesi» başlamadan 30 dakika önce hatırlatacağım.",
        "pt": "Toque em «Jogar» — seu robô está esperando no hangar.\nVou te lembrar 30 minutos antes do chefe mundial e da «Torre de Sangue»."},
    "hint": {
        "ru": "Игра открывается кнопкой «Играть» 👇", "en": "The game opens with the «Play» button 👇",
        "uk": "Гра відкривається кнопкою «Грати» 👇", "es": "El juego se abre con el botón «Jugar» 👇",
        "tr": "Oyun «Oyna» düğmesiyle açılır 👇", "pt": "O jogo abre pelo botão «Jogar» 👇"},
    "boss_name": {"ru": "Владыка Ржавчины", "en": "Rust Overlord", "uk": "Володар Іржі", "es": "Señor del Óxido",
                  "tr": "Pas Efendisi", "pt": "Senhor da Ferrugem"},
    "boss": {
        "ru": "⚔ Через 30 минут — мировой босс «{name}» (в {hm} МСК).\nПортал в логово откроется в ангаре. Бей вместе со всеми и забирай добычу!",
        "en": "⚔ World boss «{name}» in 30 minutes ({hm} MSK).\nThe portal to its lair will open in the hangar. Fight alongside everyone and grab the loot!",
        "uk": "⚔ За 30 хвилин — світовий бос «{name}» (о {hm} МСК).\nПортал до лігва відкриється в ангарі. Бий разом з усіма та забирай здобич!",
        "es": "⚔ Jefe mundial «{name}» en 30 minutos ({hm} MSK).\nEl portal a su guarida se abrirá en el hangar. ¡Lucha junto a todos y llévate el botín!",
        "tr": "⚔ 30 dakika sonra dünya patronu «{name}» ({hm} MSK).\nİnine açılan portal hangarda açılacak. Herkesle birlikte savaş ve ganimeti kap!",
        "pt": "⚔ Chefe mundial «{name}» em 30 minutos ({hm} MSK).\nO portal para o covil abrirá no hangar. Lute junto com todos e pegue o saque!"},
    "tower": {
        "ru": "🩸 Через 30 минут открывается «Кровавая башня» (в {hm} МСК).\nЗапись всего 5 минут — заходи в игру заранее.",
        "en": "🩸 The «Blood Tower» opens in 30 minutes ({hm} MSK).\nSign-up lasts only 5 minutes — get into the game early.",
        "uk": "🩸 За 30 хвилин відкривається «Кривава вежа» (о {hm} МСК).\nЗапис лише 5 хвилин — заходь у гру заздалегідь.",
        "es": "🩸 La «Torre de Sangre» abre en 30 minutos ({hm} MSK).\nLa inscripción dura solo 5 minutos: entra al juego con antelación.",
        "tr": "🩸 «Kan Kulesi» 30 dakika sonra açılıyor ({hm} MSK).\nKayıt yalnızca 5 dakika sürer — oyuna erkenden gir.",
        "pt": "🩸 A «Torre de Sangue» abre em 30 minutos ({hm} MSK).\nA inscrição dura só 5 minutos — entre no jogo com antecedência."},
    "ntf_off_btn": {"ru": "🔕 Не присылать напоминания", "en": "🔕 Stop reminders", "uk": "🔕 Не надсилати нагадування",
                    "es": "🔕 No enviar recordatorios", "tr": "🔕 Hatırlatma gönderme", "pt": "🔕 Não enviar lembretes"},
    "ntf_on_btn": {"ru": "🔔 Снова присылать напоминания", "en": "🔔 Send reminders again", "uk": "🔔 Знову надсилати нагадування",
                   "es": "🔔 Volver a enviar recordatorios", "tr": "🔔 Hatırlatmaları yeniden gönder", "pt": "🔔 Voltar a enviar lembretes"},
    "ntf_off_ok": {"ru": "Напоминания выключены", "en": "Reminders turned off", "uk": "Нагадування вимкнено",
                   "es": "Recordatorios desactivados", "tr": "Hatırlatmalar kapatıldı", "pt": "Lembretes desativados"},
    "ntf_on_ok": {"ru": "Напоминания включены", "en": "Reminders turned on", "uk": "Нагадування увімкнено",
                  "es": "Recordatorios activados", "tr": "Hatırlatmalar açıldı", "pt": "Lembretes ativados"},
    "pay_stale": {"ru": "Счёт устарел, открой пополнение заново", "en": "This invoice is outdated, open the top-up again",
                  "uk": "Рахунок застарів, відкрий поповнення заново", "es": "La factura está caducada, vuelve a abrir la recarga",
                  "tr": "Fatura geçersiz, yüklemeyi yeniden aç", "pt": "A fatura expirou, abra a recarga de novo"},
    "pay_ok": {
        "ru": "⭐ Оплата получена: +{gram} GRAM на игровой баланс MetalWar.",
        "en": "⭐ Payment received: +{gram} GRAM added to your MetalWar game balance.",
        "uk": "⭐ Оплату отримано: +{gram} GRAM на ігровий баланс MetalWar.",
        "es": "⭐ Pago recibido: +{gram} GRAM en tu saldo de juego de MetalWar.",
        "tr": "⭐ Ödeme alındı: MetalWar oyun bakiyene +{gram} GRAM eklendi.",
        "pt": "⭐ Pagamento recebido: +{gram} GRAM no seu saldo de jogo do MetalWar."},
    "invoice_desc": {
        "ru": "Пополнение игрового баланса MetalWar: {stars} ⭐ → {gram} GRAM",
        "en": "MetalWar game balance top-up: {stars} ⭐ → {gram} GRAM",
        "uk": "Поповнення ігрового балансу MetalWar: {stars} ⭐ → {gram} GRAM",
        "es": "Recarga del saldo de juego de MetalWar: {stars} ⭐ → {gram} GRAM",
        "tr": "MetalWar oyun bakiyesi yükleme: {stars} ⭐ → {gram} GRAM",
        "pt": "Recarga do saldo de jogo do MetalWar: {stars} ⭐ → {gram} GRAM"},
    "season_win": {
        "ru": "🏆 Сезон {key} завершён! Ты занял {place} место ({pts} очков сезона). Приз: {usdt} USDT в GRAM. "
              "После подтверждения админом забери его в игре: Меню → Сезон → Рейтинг.",
        "en": "🏆 Season {key} is over! You took place {place} ({pts} season points). Prize: {usdt} USDT in GRAM. "
              "Once an admin confirms it, claim it in the game: Menu → Season → Ranking.",
        "uk": "🏆 Сезон {key} завершено! Ти посів {place} місце ({pts} очок сезону). Приз: {usdt} USDT у GRAM. "
              "Після підтвердження адміном забери його в грі: Меню → Сезон → Рейтинг.",
        "es": "🏆 ¡La temporada {key} ha terminado! Quedaste en el puesto {place} ({pts} puntos de temporada). Premio: {usdt} USDT en GRAM. "
              "Cuando un admin lo confirme, recógelo en el juego: Menú → Temporada → Clasificación.",
        "tr": "🏆 {key} sezonu bitti! {place}. oldun ({pts} sezon puanı). Ödül: GRAM olarak {usdt} USDT. "
              "Bir yönetici onayladıktan sonra oyunda al: Menü → Sezon → Sıralama.",
        "pt": "🏆 A temporada {key} terminou! Você ficou em {place}º lugar ({pts} pontos de temporada). Prêmio: {usdt} USDT em GRAM. "
              "Depois que um admin confirmar, resgate no jogo: Menu → Temporada → Ranking."},
}


def norm(code):
    """Код языка Telegram → язык игры (как при первом запуске игры)."""
    base = str(code or "").strip().lower()[:2]
    if not base:
        return DEFAULT
    if base in ("ru", "be", "kk"):
        return "ru"
    return base if base in LANGS else "en"


def t(key, lang, **kw):
    tr = TEXTS[key]
    s = tr.get(lang) or tr["en"]
    return s.format(**kw) if kw else s


# ---------- язык игрока ----------
_cache = {}                     # uid → язык из игры (что уже записано в bot_notify)


async def _store(uid, lang):
    from sqlalchemy import update
    from db import SessionLocal
    from db_atomic import insert_ignore
    from models import BotNotify
    async with SessionLocal() as s:
        await s.execute(insert_ignore(BotNotify.__table__, tg_id=uid, off=False, blocked=False, updated=0, lang=lang))
        await s.execute(update(BotNotify).where(BotNotify.tg_id == uid).values(lang=lang).execution_options(synchronize_session=False))
        await s.commit()


async def remember(uid, lang):
    """Язык из сохранения игры. В базу пишем только при смене (сохранения идут каждые 10 с)."""
    if lang not in LANGS or _cache.get(uid) == lang:
        return
    try:
        await _store(uid, lang)
        _cache[uid] = lang
        if len(_cache) > 200_000:
            _cache.clear()
    except Exception:
        log.exception("botlang: не удалось запомнить язык %s", uid)


async def lang_of(uid, tg_code=None):
    """Язык для сообщения игроку: выбранный в игре, иначе — из Telegram."""
    if uid in _cache:
        return _cache[uid]
    try:
        from sqlalchemy import select
        from db import SessionLocal
        from models import BotNotify
        async with SessionLocal() as s:
            lang = (await s.execute(select(BotNotify.lang).where(BotNotify.tg_id == uid))).scalar()
        if isinstance(lang, str) and lang in LANGS:
            _cache[uid] = lang
            return lang
    except Exception:
        log.exception("botlang: не удалось прочитать язык %s", uid)
    return norm(tg_code)
