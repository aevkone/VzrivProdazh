#!/usr/bin/python3 -I
# VzrivProdazh · install the Pages connector into the existing local HTML only.
import hashlib, os, sys, tempfile
from pathlib import Path
APP=Path.home()/'Library'/'Application Support'/'VzrivProdazh'
FILE=APP/'index.html'
MARK='// VzrivProdazh Pages connector v1.'
OLD='9560d9531340581c88533128389ba74a0aabb941a425e822f245d35ea85f86b6'
JS=r"""// VzrivProdazh Pages connector v1. Runs on the loopback origin only.
function servePages(){
  const target='https://aevkone.github.io'
  const allowed=new Set([key,rxKey,bookKey,audKey,prospectsKey,authorsKey,marketKey])
  const actions=new Set(('accounts cycles history research sources people search review series count match research-sources research-start research-stop retry-read stop-author stop start apply react discovery-start discovery-stop').split(' '))
  const prompts={react:'Поставить реакцию',start:'Запустить расписание реакций',apply:'Изменить профиль', 'discovery-start':'Запустить поиск с реакциями'}
  const read=()=>Object.fromEntries([...allowed].map(k=>[k,localStorage.getItem(k)]))
  let port=null, live=false, peer=window.opener
  $('header').hidden=true
  function screen(title,desc,action,callback){
    main.innerHTML='<section class="card stack"><small>The Start Machine · VzrivProdazh</small><h1>'+esc(title)+'</h1><p>'+esc(desc)+'</p><button class="primary" id="pairButton">'+esc(action)+'</button></section>'
    $('#pairButton').onclick=callback
  }
  function stop(){
    live=false
    if(port){port.postMessage({type:'bye'});port.close();port=null}
    screen('Связь завершена','Продолжить работу можно в панели на GitHub Pages.','Закрыть окно',()=>window.close())
  }
  function current(){
    if(!live||peer.closed){stop();return false}
    return true
  }
  async function handle({data:m}){
    if(!current()||!Number.isSafeInteger(m?.id))return
    const reply=payload=>{if(live)port.postMessage({id:m.id,...payload})}
    try{
      if(m.op==='write'&&allowed.has(m.key)&&typeof m.value==='string'){
        const v=JSON.parse(m.value)
        if(!v||typeof v!=='object')throw Error('Недопустимый формат записи.')
        if(localStorage.getItem(m.key)!==m.before)throw Error('Данные на Mac изменились в другой вкладке. Подключитесь заново.')
        localStorage.setItem(m.key,m.value)
        reply({result:true})
      }else if(m.op==='api'&&actions.has(m.action)){
        if(Object.hasOwn(prompts,m.action)&&!window.confirm(prompts[m.action]+' для @'+String(m.data?.handle||'')+' в Telegram?'))throw Error('Действие отменено на Mac.')
        reply({result:await request(m.action,m.data)})
      }else throw Error('Эта команда недоступна.')
    }catch(e){reply({error:e.message,temporary:!!e.temporary,rejected:!!e.rejected})}
  }
  window.addEventListener('message',e=>{
    if(port||!peer||e.origin!==target||e.source!==peer||e.data!=='vzriv:hello:1'||e.ports.length!==1)return
    port=e.ports[0]
    screen('Подключить эту вкладку?','Только если вы сами открыли VzrivProdazh на aevkone.github.io. Вкладка получит доступ к контактам, журналу и управлению Telegram до отключения. Ключи и сеанс останутся на Mac.','Подключить к GitHub Pages',()=>{
      if(live||!port||peer.closed)return stop()
      try{
        const data=read()
        live=true
        port.onmessage=handle
        port.postMessage({type:'ready',data})
        screen('Mac подключён','Вернитесь в панель на GitHub Pages. Оставьте это окно открытым. Для отправки реакций, запуска расписания и изменения профиля здесь появится подтверждение.','Отключить',stop)
        peer.focus()
      }catch{stop()}
    })
  })
  window.addEventListener('storage',e=>{
    if(live&&e.storageArea===localStorage&&(e.key===null||allowed.has(e.key)))port.postMessage({type:'changed',data:read()})
  })
  window.addEventListener('pagehide',stop)
  setInterval(()=>{if(live&&peer.closed)stop()},2000)
  screen('Подключение к панели','Если запрос не появился, разрешите открытие окон для панели или откройте GitHub Pages отсюда. Используйте тот же браузер, где работали с контактами.','Открыть GitHub Pages',()=>{
    if(port||live)return
    peer=window.open(target+'/VzrivProdazh/#pair-contacts','_blank')
  })
  if(peer)peer.postMessage('vzriv:mac:1',target)
}"""
def install():
    if APP.is_symlink() or FILE.is_symlink() or not FILE.is_file():
        raise SystemExit('Установленная панель VzrivProdazh не найдена.')
    raw=FILE.read_bytes()
    if MARK.encode() in raw:
        print('Подключение уже установлено.')
        return
    if hashlib.sha256(raw).hexdigest()!=OLD:
        raise SystemExit('Версия панели изменилась. Файл не изменён.')
    old=raw.decode()
    head,tail=old.split('\nrender()\nif(local){\n')
    new=head+'\n'+JS+"\nif(local&&location.hash==='#pair'){servePages()}else{\nrender()\nif(local){\n"+tail.replace('</script></body>', '}\n</script></body>')
    if new.count(MARK)!=1 or new.count('</script></body>')!=1:
        raise SystemExit('Неподдерживаемая версия панели.')
    with tempfile.NamedTemporaryFile(dir=APP,prefix='index-before-pages-',suffix='.bak',delete=False) as b:
        b.write(raw)
    with tempfile.NamedTemporaryFile(dir=APP,prefix='pages-',delete=False) as f:
        f.write(new.encode())
    if FILE.read_bytes()!=raw:
        os.unlink(f.name)
        raise SystemExit('Панель была обновлена во время установки. Изменения отменены.')
    os.replace(f.name,FILE)
    if FILE.read_bytes()!=new.encode():
        raise SystemExit('Не удалось проверить сохранение.')
    print('Резервная копия:',b.name)
if __name__=='__main__':
    install()
    print('На https://aevkone.github.io/VzrivProdazh/#contacts нажмите «Подключить Mac».')
