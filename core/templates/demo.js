const $ = s => document.querySelector(s), all = s => [...document.querySelectorAll(s)]
const rows = all('.row'), articles = all('article'), marks = JSON.parse($('#marks').textContent)
const panel = $('aside'), dialog = $('dialog'), input = $('dialog input')
let selected = rows[0], opened = null, queue = 'all', choice = 0, saving = Promise.resolve()
const marked = (row, key) => marks[row.dataset.id]?.includes(key)
const matches = (row,q) => q === 'all' || (q === 'bell' ? marked(row,'bell') :
    !marked(row,'done') && (q === '1' ? marked(row,'wait') : row.dataset.q === q))
const visible = () => rows.filter(r => !r.hidden)
function select(row) {
    selected = row
    rows.forEach(r => r.classList.toggle('focus',r === row))
    row?.scrollIntoView({block:'nearest'})
}
function paint() {
    for (const btn of all('#queues button')) {
        btn.querySelector('b').textContent = rows.filter(r => matches(r,btn.dataset.q)).length
        btn.setAttribute('aria-pressed', btn.dataset.q === queue)
    }
    for (const row of rows) {
        row.hidden = !matches(row,queue)
        for(const btn of row.querySelectorAll('[data-flag]'))
            btn.setAttribute('aria-pressed',!!marked(row,btn.dataset.flag))
    }
    $('#empty').hidden = visible().length > 0
    if (!selected || selected.hidden) select(visible()[0])
}
function showList() {
    panel.hidden = true
    document.body.classList.toggle('list',innerWidth < 1196)
    scrollTo(0,0)
}
function filter(q) {
    queue = q
    showList()
    paint()
    select(visible()[0])
}
function openRow(row) {
    if (!row) return
    if (row.hidden) filter('all')
    document.body.classList.remove('list')
    panel.hidden = true
    opened = row
    select(row)
    $('#intro').hidden = true
    rows.forEach((r,i) => {
        r.classList.toggle('read',r === row)
        articles[i].hidden = r !== row
    })
    $('#reader').scrollTop = 0
}
function move(step) {
    const list = visible()
    const next = list[list.indexOf(selected)+step]
    if(next) {
        if(innerWidth < 1196 || (!panel.hidden && innerWidth < 1576)) showList()
        select(next)
    }
}
function mark(row,flag,advance=false) {
    if(!row) return
    const id = row.dataset.id
    const active = advance || !marked(row,flag)
    const flags = new Set(marks[id])
    if(active) flags.add(flag)
    else flags.delete(flag)
    marks[id] = [...flags]
    const index = visible().indexOf(row)
    paint()
    if(row.hidden) select(visible()[index] || visible().at(-1))
    if(advance) {
        if(!row.hidden) move(1)
        if(opened) openRow(selected)
    }
    saving = saving.then(async () => {
        const response = await fetch('/demo/',{method:'POST',
            headers:{'X-CSRFToken':$('[name=csrfmiddlewaretoken]').value},
            body:new URLSearchParams({row:id,flag,active:active?'1':'0'})})
        if(!response.ok || response.redirected) throw Error()
    }).catch(() => {
        const notice = $('output')
        notice.textContent = 'Не удалось сохранить пометки. Обновите страницу.'
        notice.hidden = false
    })
}
function showPanel(title) {
    document.body.classList.remove('list')
    panel.querySelector('h2').textContent = title
    panel.hidden = false
    panel.scrollIntoView({inline:'end'})
}
function reply() {
    if(!selected) return
    openRow(selected)
    const article = articles[rows.indexOf(selected)]
    article.querySelector('label').hidden = false
    article.querySelector('textarea').focus()
}
function back() {
    if(dialog.open) {input.blur(); dialog.close(); return}
    if(!panel.hidden) { panel.hidden = true; scrollTo(0,0); return }
    const editor = $('article:not([hidden]) label:not([hidden])')
    if(editor) { document.activeElement.blur(); editor.hidden = true; return }
    if(document.body.classList.contains('list')) {document.body.classList.remove('list'); return}
    if(queue !== 'all') return filter('all')
    if(opened) {
        articles[rows.indexOf(opened)].hidden = true
        opened.classList.remove('read')
        opened = null
        $('#intro').hidden = false
    }
    showList()
}
function results() {
    const query = input.value.toLocaleLowerCase().trim()
    const actions = [
        ['Поиск по почте',()=>{input.value='';palette(true)}],
        ['Счета',()=>showPanel('Счета')],['Клиенты',()=>showPanel('Клиенты')],
        ['Напомнить',()=>mark(selected,'bell')],['Обработать',()=>mark(selected,'done',true)]
    ]
    const choices = $('#choices')
    choices.replaceChildren()
    const add = (name,fn) => {
        const btn = document.createElement('button')
        btn.textContent = name
        btn.onclick = () => {input.blur(); dialog.close(); fn()}
        choices.append(btn)
    }
    if(!input.dataset.search) for(const [name,fn] of actions)
        if(name.toLowerCase().includes(query)) add(name,fn)
    rows.forEach((row,i)=>{
        if((row.textContent+articles[i].textContent).toLowerCase().includes(query))
            add(row.querySelector('strong').textContent+' · '+row.querySelector('span').textContent,()=>openRow(row))
    })
    if(!choices.childElementCount) choices.textContent='Ничего не найдено'
    choice = 0
    choices.firstElementChild?.classList.add('selected')
}
function palette(search=false) {
    input.dataset.search = search?'1':''
    input.value=''
    input.placeholder = search?'Поиск по всей почте':'Команда или поиск по всей почте'
    results()
    dialog.showModal()
    input.focus()
}
input.oninput = results
input.onkeydown = e => {
    const buttons = all('#choices button')
    if(e.isComposing || !buttons.length) return
    if(e.code === 'Enter') {
        e.preventDefault()
        input.blur()
        return buttons[choice].click()
    }
    if(!['ArrowDown','ArrowUp'].includes(e.code)) return
    e.preventDefault()
    buttons[choice].classList.remove('selected')
    choice = (choice+(e.code==='ArrowDown'?1:-1)+buttons.length)%buttons.length
    buttons[choice].classList.add('selected')
    buttons[choice].scrollIntoView({block:'nearest'})
}
document.addEventListener('keydown',e=>{
    if(e.isComposing || e.defaultPrevented) return
    if(e.code === 'Escape') { e.preventDefault(); back(); return }
    if(dialog.open || e.target.closest?.('input,textarea,[contenteditable]') || e.altKey || e.metaKey) return
    if(e.ctrlKey) {
        if(e.code==='KeyK') {e.preventDefault(); palette()}
        return
    }
    if(e.code==='Enter' && e.target.closest?.('button')) return
    const fn = {KeyJ:()=>move(1), KeyK:()=>move(-1), Enter:()=>openRow(selected),
        KeyE:()=>mark(selected,'done',true), KeyR:reply, KeyW:()=>mark(selected,'wait'),
        KeyS:()=>mark(selected,'star'), KeyT:()=>mark(selected,'bell')}[e.code]
    if(fn) {e.preventDefault(); document.activeElement.blur(); fn()}
})
for(const row of rows) {
    row.querySelector('.open').onclick = () => openRow(row)
    for(const btn of row.querySelectorAll('[data-flag]'))
        btn.onclick = () => {select(row); mark(row,btn.dataset.flag)}
}
for(const btn of all('[data-panel]')) btn.onclick = ()=>showPanel(btn.dataset.panel)
for(const btn of all('#queues button')) btn.onclick = ()=>filter(btn.dataset.q)
for(const btn of all('.reply')) btn.onclick = ()=>{select(opened);reply()}
$('#mail').onclick = ()=>filter('all')
$('#bells').onclick = ()=>filter('bell')
$('#commands').onclick = $('#paletteBtn').onclick = ()=>palette()
$('#closePanel').onclick = $('#back').onclick = back
paint()
openRow(selected)
