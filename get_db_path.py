from app.db.session import SessionLocal
from app.models.account import Account

db = SessionLocal()
acc17 = db.query(Account).filter(Account.id == 17).first()
if acc17:
    print("Acc 17 name:", acc17.name)
    print("Acc 17 path:", acc17.cloak_profile_path)
