"""Visible DOM scanner; authentication stays manual in the isolated Chrome profile."""
from __future__ import annotations

import ctypes
import json
import re
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit, parse_qs


def relative_date(label, now):
    m=re.search(r'(\d+)\s*(мин\.?|мес\.?|ч\.?|дн\.?|нед\.?|г\.?|minutes?|months?|mo|hours?|days?|weeks?|years?|yrs?|[mhdwy])(?=\s|[.•]|$)',label,re.I)
    if not m:return None
    unit=m.group(2).lower()
    if unit.startswith(('мес','mo')):seconds=30*86400
    elif unit.startswith(('г','y')):seconds=365*86400
    else:seconds=60 if unit.startswith(('мин','min')) or unit=='m' else 3600 if unit.startswith(('ч','hour')) or unit=='h' else 604800 if unit.startswith(('нед','week')) or unit=='w' else 86400
    return now-timedelta(seconds=int(m.group(1))*seconds)


def public_link(value):
    value=value.strip()
    p=urlsplit(value)
    if p.scheme!='https' or p.username:return None
    if p.hostname=='lnkd.in':return value
    if p.hostname in ('www.linkedin.com','linkedin.com') and p.path.startswith(('/posts/','/feed/update/')):return value
    return None


def _clipboard_sequence():
    return ctypes.windll.user32.GetClipboardSequenceNumber()


def _open_clipboard(user):
    # Another program (clipboard history, a messenger) may hold the clipboard for a moment.
    for attempt in range(10):
        if user.OpenClipboard(None):return
        if attempt<9:time.sleep(0.1)
    raise RuntimeError('Буфер занят')


def _copied_link():
    # Called only after our copy-post-link UI action changed the clipboard sequence.
    from ctypes import wintypes
    user,kernel=ctypes.windll.user32,ctypes.windll.kernel32
    user.GetClipboardData.argtypes=[wintypes.UINT];user.GetClipboardData.restype=wintypes.HANDLE
    kernel.GlobalLock.argtypes=[wintypes.HGLOBAL];kernel.GlobalLock.restype=wintypes.LPVOID
    kernel.GlobalUnlock.argtypes=[wintypes.HGLOBAL]
    _open_clipboard(user)
    handle=None;pointer=None
    try:
        handle=user.GetClipboardData(13)
        pointer=kernel.GlobalLock(handle) if handle else None
        return ctypes.wstring_at(pointer) if pointer else ''
    finally:
        if pointer:kernel.GlobalUnlock(handle)
        user.CloseClipboard()


def _menu_items(page):
    """Visible items of the open post menu, for the error text: which command LinkedIn offered instead."""
    try:
        items=page.locator('[role="menu"] [role="menuitem"], .artdeco-dropdown__content-inner li').evaluate_all(
            'els=>els.filter(e=>e.getClientRects().length).map(e=>e.innerText.trim().split("\\n")[0])')
        return ' | '.join(dict.fromkeys(i for i in items if i))[:300] or 'пусто'
    except Exception as exc:
        return f'не прочитано ({type(exc).__name__})'


def _permalink(page,card):
    from .sources.linkedin_posts import post_identity
    # LinkedIn can leave the previous post menu open after copying its link.
    page.keyboard.press('Escape')
    try:
        card.get_by_role('button',name=re.compile('Открыть меню управления|Open control menu',re.I)).first.click(timeout=5000)
    except Exception as exc:
        raise RuntimeError('Не открылось меню поста: '+str(exc).replace('\n',' ')[:500]) from exc
    sequence=_clipboard_sequence()
    copy_link=page.get_by_text(re.compile(r'^(Скопировать ссылку на публикацию|Copy link to post)$',re.I))
    try:
        try:
            copy_link.wait_for(state='visible',timeout=MENU_MS)  # 10.12: было 0,8 с — меню не успевало открыться
        except Exception:
            # The menu may appear just after the wait timed out. Reset it before
            # retrying: clicking an already open menu button would close it.
            page.keyboard.press('Escape')
            card.get_by_role('button',name=re.compile('Открыть меню управления|Open control menu',re.I)).first.click(timeout=5000)
        copy_link.click(timeout=5000)
    except Exception as exc:
        raise RuntimeError('Нет команды копирования ссылки; меню: '+_menu_items(page)+'; '
                           +str(exc).replace('\n',' ')[:300]) from exc
    # Ждём ссылку LinkedIn в буфере. Чужой текст (другая программа успела записать в буфер, 10.12) —
    # не ответ: ждём дальше. Содержимое буфера в лог не пишем — там могут быть личные данные.
    until=time.monotonic()+5;link=None;foreign=False
    while time.monotonic()<until:
        current=_clipboard_sequence()
        if current!=sequence:
            sequence=current;link=public_link(_copied_link())
            if link:break
            foreign=True
        page.wait_for_timeout(100)
    if not link:
        raise RuntimeError('Не удалось скопировать ссылку поста'
                           +(': буфер обмена занят другой программой' if foreign else ''))
    if urlsplit(link).hostname!='lnkd.in':return post_identity(link)
    detail=page.context.new_page()
    try:
        detail.goto(link,wait_until='domcontentloaded',timeout=15000)
        return post_identity(detail.url)
    finally:
        detail.close()
        page.bring_to_front()


# Спокойный темп (10.12, просьба пользователя): страница и каждый пост успевают прогрузиться
SETTLE_MS=5000   # после открытия страницы, до первого поста
CARD_MS=2000     # перед каждым постом: прокрутить к нему и дать отрисоваться
SCROLL_MS=4000   # после прокрутки ленты — подгрузка следующих постов
MENU_MS=2500     # меню поста: ждать пункт «Скопировать ссылку», прежде чем открыть меню заново


def _main(page,path='/search/results/content/',allow_empty=False):
    parsed=urlsplit(page.url)
    if parsed.hostname!='www.linkedin.com' or parsed.path!=path:
        raise RuntimeError('LinkedIn требует ручной вход или показал защитную страницу')
    main=page.get_by_role('main')
    main.wait_for(state='visible',timeout=12000)
    try:
        page.wait_for_function("""() => {
            const m=document.querySelector('main');
            return m && (m.querySelector('[data-testid="expandable-text-box"]') || /Поиск не дал результатов|No results found|No results/.test(m.innerText));
        }""",timeout=15000)
    except Exception as exc:
        # A recruiter's own page (URL already checked above) without post cards: no or hidden posts.
        if allow_empty and 'Timeout' in type(exc).__name__:
            return None
        raise
    return main


def scan(page,command):
    deadline=time.monotonic()+int(command.get('timeout_sec',75))
    page.set_default_timeout(5000)
    from .sources.linkedin_posts import profile_page, text_mark, unique_tags
    days=int(command.get('days',7))
    profile='profile' in command
    if profile:
        # A recruiter's own page: a person's activity is newest first, a company's posts are sorted
        # by popularity. The date is read before the (slow) link copy; old posts are never opened.
        url,stop_on_old=profile_page(command['profile'])
    else:
        tag=command['hashtag']
        unique_tags([tag])
        # No datePosted filter: with it LinkedIn returned nothing for Russian phrase queries (27.11).
        # Results are newest first, so the date is read before the link copy and the scan stops at the
        # first post older than `days`.
        url='https://www.linkedin.com/search/results/content/?'+urlencode(
            {'keywords':tag,'sortBy':'"date_posted"'})
        stop_on_old=True
    page.goto(url,wait_until='domcontentloaded',timeout=25000)
    main=_main(page,urlsplit(url).path,allow_empty=profile)
    if main is None:
        return {'posts':[],'complete':True,'scanned':0,'seen':0,'errors':[],'undated':0,'empty':True}
    page.wait_for_timeout(SETTLE_MS)
    if not main.locator('[data-testid="expandable-text-box"]').count() and re.search(
            'Поиск не дал результатов|No results found|No results',main.inner_text()):
        return {'posts':[],'complete':True,'scanned':0,'errors':[]}
    # потолки: 60 новых постов и 10 прокруток — для агрегаторов (~20 постов в сутки, после выходных ~60; 11.12)
    limit=max(1,min(int(command.get('max_posts',8)),60))
    max_scrolls=max(0,min(int(command.get('max_scrolls',1)),10))
    seen=set(command.get('seen_ids',[]));visited=set();posts=[];errors=[];scanned=0;known=0
    # Posts read in earlier runs. In newest-first results (search, a person's activity) the first such post
    # is a boundary: everything below it was read before (01.12). Posts found earlier in this run are not.
    boundary=set(command.get('known_ids',[])) if stop_on_old else set()
    reached_old=False;undated=0;exhausted=False;shown=None
    # Посты прошлых выпусков узнаём по тексту, без копирования ссылки (~5 с на пост; 15.12)
    marks=set(command.get('seen_marks',[]));known_marks=[]
    # The card limit applies to new posts only: already known cards still cost a permalink copy,
    # but must not hide fresh posts further down the results. Scrolls and the deadline bound the rest.
    stale=0  # подряд подгрузок ленты без единого свежего поста (лента компании — по популярности, 11.12)
    for scroll in range(max_scrolls+1):
        cards=main.locator('[role="listitem"]').filter(has=page.locator('[data-testid="expandable-text-box"]'))
        if shown is not None and cards.count()<=shown:
            exhausted=True;break  # the scroll added no cards: every result has been read
        shown=cards.count();fresh=0;looked=0
        for index in range(cards.count()):
            card=cards.nth(index)
            token=card.get_attribute('componentkey') or str(index)
            if token in visited:continue
            if len(posts)>=limit or time.monotonic()>deadline:break
            visited.add(token);scanned+=1;looked+=1
            if card.get_attribute('componentkey'):
                # Search cards can reorder after a new-tab visit. Never bind text to an nth index.
                card=main.locator('[role="listitem"][componentkey='+json.dumps(token)+']')
            try:
                card.scroll_into_view_if_needed(timeout=5000)
            except Exception:
                pass  # пост уже на экране или ушёл из выдачи — дальше это видно по чтению текста
            page.wait_for_timeout(CARD_MS)
            first=card.locator('[data-testid="expandable-text-box"]').nth(0).inner_text(timeout=5000)
            posted=relative_date(card.inner_text().split(first[:50],1)[0],datetime.now())
            if posted is None and profile:
                undated+=1;continue  # on a profile page an undated card is not a post (search keeps it)
            if posted is not None and posted<datetime.now()-timedelta(days=days):
                if stop_on_old:
                    reached_old=True;break
                continue
            fresh+=1
            mark=text_mark(first)
            if mark in marks:
                known+=1
                if stop_on_old:
                    reached_old=True;break  # выдача «сначала новые»: ниже всё читано раньше
                continue
            stage='ссылка'
            try:
                key,permalink=_permalink(page,card)
                if key in seen or key in boundary:
                    known+=1
                    known_marks.append(mark)  # в следующий раз узнаем по тексту
                    if key in boundary:
                        reached_old=True;break
                    continue
                boxes=card.locator('[data-testid="expandable-text-box"]')
                stage='полный текст'
                texts=[]
                for body_index in range(boxes.count()):
                    body=boxes.nth(body_index)
                    expand=body.locator('[data-testid="expandable-text-button"]')
                    if expand.count() and expand.first.is_visible():expand.first.click(timeout=4000)
                    if expand.count() and expand.first.is_visible():raise RuntimeError('Текст остался свёрнутым')
                    part=body.inner_text(timeout=5000)
                    if part and part not in texts:texts.append(part)
                # Keep a reposter's closing note/restrictions as well as the quoted vacancy.
                text='\n\n'.join(texts)
                header=card.inner_text().split(text[:50],1)[0]
                published=relative_date(header,datetime.now())
                if published and published<datetime.now()-timedelta(days=days):continue
                authors=card.locator('a[href*="/in/"], a[href*="/company/"]')
                author=next((authors.nth(i).inner_text().split('\n')[0].strip() for i in range(authors.count())
                             if authors.nth(i).inner_text().strip()),'')
                links=boxes.locator('a[href]').evaluate_all('els=>els.map(e=>e.href)')
                normalized=[]
                for link in links:
                    p=urlsplit(link)
                    if p.hostname=='www.linkedin.com' and p.path=='/safety/go/':link=parse_qs(p.query).get('url',[link])[0]
                    if urlsplit(link).scheme=='https':normalized.append(link)
                posts.append(dict(id=key,url=permalink,author=author,text=text,complete=True,mark=mark,
                                  published_at=published.isoformat(timespec='seconds') if published else None,
                                  links=normalized))
            except Exception as exc:
                errors.append(stage+': '+type(exc).__name__+': '+str(exc).split('\n')[0][:600])
                page.keyboard.press('Escape')
        stale=stale+1 if looked and not fresh else 0
        if profile and not stop_on_old and stale>=2:
            reached_old=True  # две подгрузки подряд — только старые посты: свежих ниже нет
        if reached_old or len(posts)>=limit or time.monotonic()>deadline:break
        if scroll<max_scrolls:
            cards.last.evaluate("""el=>{
                for(let node=el.parentElement;node;node=node.parentElement){
                    if(node.scrollHeight>node.clientHeight+1 && /auto|scroll/.test(getComputedStyle(node).overflowY)){
                        node.scrollTop=node.scrollHeight;return;
                    }
                }
                document.scrollingElement.scrollTop=document.scrollingElement.scrollHeight;
            }""")
            page.wait_for_timeout(SCROLL_MS)
    if profile:
        # A person's page read up to an old post is complete; a company page is bounded by its limits.
        if not reached_old and len(posts)>=limit:errors.append(f'Достигнут лимит {limit} карточек профиля')
        if not reached_old and time.monotonic()>deadline:errors.append('Исчерпан бюджет времени профиля')
        return {'posts':posts,'complete':not errors,'scanned':scanned,'seen':known,'errors':errors,'known_marks':known_marks,
                'undated':undated}
    # Newest-first results read down to a post older than the window are complete.
    if len(posts)>=limit and not reached_old:errors.append(f'Достигнут лимит {limit} карточек; выдача просмотрена частично')
    if time.monotonic()>deadline and not reached_old:errors.append('Исчерпан бюджет времени тега')
    if len(posts)<limit and time.monotonic()<=deadline and not exhausted and not reached_old:
        errors.append('Достигнут лимит прокруток; полнота выдачи не подтверждена')
    return {'posts':posts,'complete':not errors,'scanned':scanned,'seen':known,'errors':errors,'known_marks':known_marks}
