from app.db.session import SessionLocal
from app.models.account import Account
db = SessionLocal()
acc = db.query(Account).filter(Account.id == 17).first()
print("Proxy:", acc.proxy_config)
