"""Server-calculated checkout totals and manual UPI payment requests."""
from main import app, db, owner, customer, settings, P, Depends, HTTPException, uid
from pydantic import BaseModel, Field
from urllib.parse import urlencode
import json, time
class Rates(BaseModel):
    bw_paise:int=Field(default=200,ge=0,le=1000000)
    color_paise:int=Field(default=1000,ge=0,le=1000000)
    duplex_discount:int=Field(default=0,ge=0,le=100)
    minimum_paise:int=Field(default=0,ge=0,le=1000000)
    upi_id:str=Field(default='',max_length=100,pattern=r'^[a-zA-Z0-9._@-]*$')
    payee:str=Field(default='Shop PMT',max_length=100)
def rates(c):
    r=c.execute("SELECT value FROM settings WHERE key='rates'").fetchone()
    if r: return Rates(**json.loads(r[0]))
    s=settings(c)
    return Rates(bw_paise=round(s['bw']*100),color_paise=round(s['color']*100),payee=s['shop'])
@app.get(P+'/owner/rates',dependencies=[Depends(owner)])
def get_rates():
    with db() as c: return rates(c)
@app.put(P+'/owner/rates',dependencies=[Depends(owner)])
def save_rates(b:Rates):
    with db() as c: c.execute("INSERT OR REPLACE INTO settings VALUES('rates',?)",(b.model_dump_json(),))
    return b
def calculate(c,b):
    r=rates(c)
    rate=r.color_paise if b.color else r.bw_paise
    subtotal=rate*b.pages*b.copies
    return {'rate':rate/100,'pages':b.pages,'copies':b.copies,'total':max(r.minimum_paise,round(subtotal*(100-r.duplex_discount)/100) if getattr(b,'duplex',False) else subtotal)/100}
@app.get(P+'/orders/{oid}/upi')
def upi(oid:str,sid=Depends(customer)):
    with db() as c:
        o=c.execute('SELECT price FROM orders WHERE id=? AND session=?',(oid,sid)).fetchone()
        if not o: raise HTTPException(404)
        r=rates(c)
        if not r.upi_id: raise HTTPException(409,'UPI not configured')
        total=round(json.loads(o[0])['total']*100)
        paid=c.execute("SELECT COALESCE(SUM(amount_paise),0) FROM payments WHERE order_id=? AND status='verified'",(oid,)).fetchone()[0]
        amount=total-paid
        if amount<=0: raise HTTPException(409,'No balance')
    return {'uri':'upi://pay?'+urlencode({'pa':r.upi_id,'pn':r.payee,'am':f'{amount/100:.2f}','cu':'INR','tn':oid}),'amount_paise':amount,'verification':'Manual owner confirmation required'}

@app.get(P+'/orders/{oid}/upi-qr')
def qr(oid:str,sid=Depends(customer)):
    from fastapi.responses import Response
    import qrcode, io
    data=upi(oid,sid)
    img=qrcode.make(data['uri'])
    out=io.BytesIO(); img.save(out,format='PNG')
    return Response(out.getvalue(),media_type='image/png',headers={'Cache-Control':'no-store'})
