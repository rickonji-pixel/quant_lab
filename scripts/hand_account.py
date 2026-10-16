"""A one-minute exercise: change one price and inspect the ledger yourself."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core.account import Account
from core.common import dumps
from core.fixtures import rules
a=Account(rules())
a.fill('buy','2024-01-02','buy',500,'10')
print(dumps({'after_buy':a.mark('2024-01-02','10.50')}))
a.fill('sell','2024-01-03','sell',500,'11')
print(dumps({'final_cash':str(a.cash),'ledger':a.ledger,'fills':a.fills}))
