"""Refresh the public dashboard using public PriceCharting product pages.
No login, tokens or browser automation. Source failures retain dated old rows.
"""
from html.parser import HTMLParser
from html import escape
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from datetime import datetime
from zoneinfo import ZoneInfo
import re, time, sys

class Node:
    def __init__(self, tag='', attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []
    def text(self):
        return ''.join(c.text() if isinstance(c,Node) else c for c in self.children)
    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c,Node): yield from c.walk()
    def find(self, tag=None, **attrs):
        return next((n for n in self.walk() if (tag is None or n.tag==tag) and all(n.attrs.get(k)==v for k,v in attrs.items())),None)

class Tree(HTMLParser):
    VOID={'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root=Node(); self.stack=[self.root]; self.feed(html)
    def handle_starttag(self,tag,attrs):
        node=Node(tag,attrs); self.stack[-1].children.append(node)
        if tag not in self.VOID: self.stack.append(node)
    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in self.VOID: self.handle_endtag(tag)
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                self.stack=self.stack[:i]; break
    def handle_data(self,data): self.stack[-1].children.append(data)

def source_url(n):
    return f'https://www.pricecharting.com/game/pokemon-30th-celebration/pikachu-{n}'

def parse_source(html,n):
    root=Tree(html).root
    title=root.find('h1')
    if not title or not re.search(rf'Pikachu\s*#{n}\b',title.text()) or '30th Celebration' not in title.text():
        raise ValueError('Card identity could not be verified')
    table=root.find(id='price_data')
    options=root.find(id='completed-auctions-condition')
    if not table or not options: raise ValueError('Missing pricing or sold-listings table')
    grades=[]
    for key,section,label in [('used_price','completed-auctions-used','Ungraded'),('graded_price','completed-auctions-graded','Grade 9'),('manual_only_price','completed-auctions-manual-only','PSA 10')]:
        cell=table.find(id=key)
        if not cell: raise ValueError('Missing price cell '+key)
        # First dollar amount is the guide value, never the daily change.
        price_text=cell.text().strip()
        match=re.search(r'\$([\d,]+\.\d{2})',price_text)
        if match: price=float(match[1].replace(',',''))
        elif price_text=='-': price=None
        else: raise ValueError('Invalid guide price')
        count_text=next((o.text().strip() for o in options.walk() if o.tag=='option' and o.attrs.get('value')==section),None)
        match=re.fullmatch(re.escape(label)+r'\s*\((\d+)\)',count_text or '')
        if not match: raise ValueError('Missing sold-listings count for '+label)
        volume=table.find('td',**{'data-show-tab':section})
        frequency=volume.find('a').text().strip() if volume and volume.find('a') else ''
        if not frequency: raise ValueError('Missing sales frequency')
        grades.append({'price':price,'count':int(match[1]),'frequency':frequency})
    # Only raw-section completed rows; exclude active marketplace advertisements.
    section=next((x for x in root.walk() if 'completed-auctions-used' in (x.attrs.get('class') or '').split() and x.find('tr') is not None),None)
    sales=[]
    if section:
        for row in section.walk():
            if row.tag!='tr' or not (row.attrs.get('id') or '').startswith('ebay-'): continue
            link=next((x for x in row.walk() if x.tag=='a' and re.match(r'https://(?:www\.)?ebay\.com/itm/\d+',x.attrs.get('href') or '')),None)
            date=re.search(r'\d{4}-\d{2}-\d{2}',row.text())
            if link and date: sales.append((date[0],link.attrs['href'].split('?')[0]))
    return grades, max(sales,default=None)

def render_row(n,img,grades,sale,checked):
    cells=''
    for i,g in enumerate(grades):
        price='-' if g['price'] is None else f"${g['price']:,.2f}"
        if i == 2 and g['price'] is not None:
            price=f'<a href="{source_url(n)}#full-prices" target="_blank" rel="noopener" title="View PSA 10 price on PriceCharting">{price}</a>'
        est='<span class="estimate">Estimate · no recorded PSA 10 sales</span>' if i==2 and g['count']==0 and g['price'] is not None else ''
        cells+=f'<td class="money">{price}<small>{g["count"]} listed sales · {escape(g["frequency"])}</small>{est}</td>'
    salehtml=f'<a href="{sale[1]}" target="_blank" rel="noopener">View raw sale ↗</a><small>{sale[0]}</small>' if sale else '-'
    return f'<tr data-card="{n}" data-checked="{checked}"><td></td><td><a href="{source_url(n)}" target="_blank" rel="noopener">{img}</a></td><td><a href="{source_url(n)}" target="_blank" rel="noopener"><b>Pikachu #{n}</b></a><small>English · {n:03d}/128</small><small>Checked {checked}</small></td><td>Pokémon<br>30th Celebration</td>{cells}<td>{salehtml}</td></tr>'

def refresh(path=Path('index.html'),fetch=None,pause=1):
    original=path.read_text()
    matches=re.findall(r'<tr data-card="(\d+)"[^>]*>.*?</tr>',original,re.S)
    if len(matches)!=30 or set(map(int,matches))!=set(range(23,53)): raise ValueError('Expected 30 unique dashboard cards')
    oldrows=re.findall(r'<tr data-card="\d+"[^>]*>.*?</tr>',original,re.S)
    now=datetime.now(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %I:%M %p %Z')
    updated=[]; failed=[]; blocked=False
    def download(url):
        req=Request(url,headers={'User-Agent':'Mozilla/5.0 (compatible; PokemonPricingDashboard/1.0)','Accept-Language':'en-US,en;q=0.9'})
        with urlopen(req,timeout=25) as response: return response.read().decode('utf-8')
    fetch=fetch or download
    for raw in oldrows:
        n=int(re.search(r'data-card="(\d+)"',raw)[1])
        try:
            if blocked: raise ValueError('Source unavailable; retaining previous data')
            if pause: time.sleep(pause)
            grades,sale=parse_source(fetch(source_url(n)),n)
            image=re.search(r'<img\b[^>]*>',raw)[0]
            updated.append(render_row(n,image,grades,sale,now))
            print(f'Updated Pikachu #{n}',flush=True)
        except Exception as error:
            if isinstance(error,HTTPError) and error.code in (403,429): blocked=True
            failed.append(n)
            # Replace any previous warning rather than accumulating them.
            raw=re.sub(r'<small class="stale">.*?</small>','',raw)
            raw=raw.replace('</b></a>','</b></a><small class="stale">Update unavailable · previous data shown</small>',1)
            updated.append(raw)
            print(f'::warning::Pikachu #{n}: {error}',flush=True)
    def sortkey(raw):
        cells=Tree(raw).root.find('tr').children
        cells=[c for c in cells if isinstance(c,Node) and c.tag=='td']
        p=re.match(r'\$([\d,]+\.\d{2})',cells[6].text())
        return (-float(p[1].replace(',','')) if p else float('inf'),int(re.search(r'data-card="(\d+)"',raw)[1]))
    updated.sort(key=sortkey)
    updated=[re.sub(r'(<tr[^>]*><td>).*?(</td>)',lambda m:m[1]+str(i)+m[2],r,count=1,flags=re.S) for i,r in enumerate(updated,1)]
    result=re.sub(r'<tbody>.*?</tbody>',lambda m:'<tbody>'+''.join(updated)+'</tbody>',original,count=1,flags=re.S)
    summary=f'30 cards, ranked by <b>PSA 10 price, highest first</b>. Last update attempt: {now}. {30-len(failed)}/30 cards refreshed. All prices in USD. Updates run daily through December 31, 2026, then monthly on the 1st starting January 2027, around 8:07 a.m. New York time.'
    if failed: summary+=' Some prices could not be refreshed; affected cards retain their previous values and are marked below.'
    result=re.sub(r'(<h1>.*?</h1>)<p>.*?</p>',lambda m:m[1]+'<p>'+summary+'</p>',result,count=1,flags=re.S)
    result=result.replace('All 30 pages supplied prices, so no price cells needed a dash.','A dash means the source has no guide price available.')
    assert result.count('src="data:image/jpeg;base64,')==30
    tmp=path.with_suffix('.tmp'); tmp.write_text(result); tmp.replace(path)
    print(f'Refresh complete: {30-len(failed)}/30 successful',flush=True)
    return 30-len(failed)

if __name__=='__main__':
    sys.exit(0 if refresh() else 1)
