from app import app, db   # make sure this is correct
from models import TreatmentCatalogue


def fix_treatment_departments():
    mapping = {
        1: 107, 2: 107, 3: 107, 4: 107,
        5: 101, 6: 101, 7: 101, 8: 101, 9: 101,
        10: 109, 11: 109, 12: 109, 13: 109,
        14: 110, 15: 110, 16: 110, 17: 110,
        18: 108, 19: 108, 20: 108,
        21: 116, 22: 116, 23: 116,
        24: 118, 25: 118, 26: 118,
        27: 123, 28: 123
    }

    for tid, did in mapping.items():
        t = TreatmentCatalogue.query.get(tid)
        if t:
            t.dept_id = did
            print(f"Updated {tid} → {did}")
        else:
            print(f"Treatment {tid} NOT FOUND")

    db.session.commit()
    print("DONE ✅")


# 🔴 IMPORTANT PART
if __name__ == "__main__":
    with app.app_context():
        fix_treatment_departments()