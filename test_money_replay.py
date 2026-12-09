"""Повтор денежного запроса не начисляет и не списывает дважды (ТЗ п. 7: «повторное выполнение транзакций»).

Каждое изменение баланса GRAM пишет операцию с уникальной меткой GramTx.ref: повтор того же запроса ловит база.
Метка должна строиться из того, что повторяется вместе с запросом (номер платежа, хеш TON, номер лота, pid покупки),
а не из времени. Здесь — список всех мест, где меняется баланс, и что в их метках.
Запуск: python -m unittest test_money_replay
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = {f: (ROOT / f).read_text(encoding="utf-8") for f in ("gram.py", "webserver.py", "seasonpts.py")}
MODELS = (ROOT / "models.py").read_text(encoding="utf-8")

# метки со временем допустимы только там, где повтор безопасен по другой причине
TIME_REF_OK = {
    "ref": "реферальный бонус — внутри той же транзакции, что и покупка с уникальной меткой: повтор покупки откатит и его",
    "withdraw": "каждая заявка на вывод — отдельная заявка со своим списанием; выплат не больше, чем списано (и ≤ 3 в ожидании)",
    "test": "тестовое начисление — только админ",
}


def moves():
    out = []
    for f, s in SRC.items():
        for m in re.finditer(r'await (?:gram\.)?move\(s, [^,]+, [^,]+, "(\w+)", (f?"[^"]*"|_shop_ref\([^)]*\)|"stars:" \+ charge_id|ref)', s):
            out.append((f, m.group(1), m.group(2)))
    return out


class Replay(unittest.TestCase):
    def test_ref_is_unique_in_db(self):
        self.assertRegex(MODELS, r"class GramTx[\s\S]*?ref: Mapped\[str\] = mapped_column\(String\(\d+\), unique=True\)")
        self.assertRegex(MODELS, r"class StarPayment[\s\S]*?charge_id: Mapped\[str\] = mapped_column\(String\(\d+\), primary_key=True\)")

    def test_every_balance_change_found(self):
        kinds = {k for _, k, _ in moves()}
        for k in ("stars", "deposit", "shop", "withdraw", "refund", "market_buy", "market_sell", "season_prize", "ref", "test"):
            self.assertIn(k, kinds)

    def test_refs_repeat_with_the_request(self):
        for f, kind, ref in moves():
            if "time_ns" in ref or "time.time" in ref:
                self.assertIn(kind, TIME_REF_OK, f"{f}: {kind} — метка от времени, повтор запроса спишет/начислит ещё раз")

    def test_shop_needs_pid(self):
        g = SRC["gram.py"]
        self.assertIn("if not PID_RE.match(pid):", g)                 # без номера покупки — отказ
        self.assertIn('ref = (await s.execute(select(GramTx.ref).where(GramTx.tg_id == uid, GramTx.kind == "shop"', g)

    def test_metrics_token_not_in_url(self):
        fn = SRC["webserver.py"][SRC["webserver.py"].index("async def metrics_page"):]
        fn = fn[:fn.index("return web.json_response(data)")]
        self.assertNotIn("request.query", fn)


if __name__ == "__main__":
    unittest.main()
