# Source assertions ec2e5c957e6b; transport UI/Companion cross-repository checks are outside this pure package.
"""Express 单据防呆体检单测(纯函数 · 无网络 · 无 DB)。

钉死防呆闸命中规范 reason、正常票放行、空信号不误伤。对应全语料真机暴露的
陷阱票(26 外币 / 30 贷项 / 24 未来日期)。买卖方同税号、押金、倒签、对方税号不是 13 位
Express 与 MR.ERP 都不拦,11-04 起我们也不拦(用户:「只要 exp 不拦,mr.erp 不拦,我们就不要拦」)。
"""
from __future__ import annotations
import sys
import unittest
import contextlib
from datetime import date
from datetime import date
from pathlib import Path
from pearnly_core.express_rules.push.doc_sanity import check_document
TODAY = date(2026, 6, 24)
VENDOR_TAX = '0107561000013'
CUSTOMER_TAX = '0105551234567'

def _fields(**over):
    f = {'seller_tax': VENDOR_TAX, 'buyer_tax': CUSTOMER_TAX, 'document_type': 'tax_invoice', 'currency': '', 'notes': '', 'category': '', 'items': [{'name': 'เหล็กเส้น SD40'}]}
    f.update(over)
    return f

def _hist(invoice_date='2025-12-01'):
    return {'invoice_date': invoice_date}

class CleanPassTests(unittest.TestCase):

    def test_normal_purchase_passes(self):
        self.assertIsNone(check_document(_fields(), _hist(), today=TODAY))

    def test_normal_sales_passes(self):
        self.assertIsNone(check_document(_fields(), _hist(), today=TODAY))

    def test_thb_currency_passes(self):
        self.assertIsNone(check_document(_fields(currency='THB'), _hist(), today=TODAY))

    def test_empty_tax_not_flagged(self):
        self.assertIsNone(check_document(_fields(seller_tax=''), _hist(), today=TODAY))

class CurrencyTests(unittest.TestCase):

    def test_usd_blocked(self):
        r = check_document(_fields(currency='USD'), _hist(), today=TODAY)
        self.assertEqual(r, 'currency_not_thb:usd')

    def test_currency_wins_over_other_flags(self):
        r = check_document(_fields(currency='EUR', seller_tax='123'), _hist(), today=TODAY)
        self.assertEqual(r, 'currency_not_thb:eur')

class CurrencyMarkerTests(unittest.TestCase):
    """currency 字段空时的外币记号兜底(对抗票 15:currency=None 但票号 INV-USD-0007)。"""

    def test_usd_in_invoice_number_blocked(self):
        r = check_document(_fields(invoice_number='INV-USD-0007'), _hist(), today=TODAY)
        self.assertEqual(r, 'currency_not_thb:usd')

    def test_dollar_symbol_next_to_amount_blocked(self):
        r = check_document(_fields(notes='Total $400.00 net 30'), _hist(), today=TODAY)
        self.assertEqual(r, 'currency_not_thb:symbol')

    def test_thai_dollar_word_blocked(self):
        r = check_document(_fields(notes='ชำระเป็นดอลลาร์สหรัฐ'), _hist(), today=TODAY)
        self.assertEqual(r, 'currency_not_thb:th-marker')

    def test_explicit_thb_skips_marker_probe(self):
        self.assertIsNone(check_document(_fields(currency='THB', invoice_number='INV-USD-0007'), _hist(), today=TODAY))

    def test_plain_invoice_number_passes(self):
        self.assertIsNone(check_document(_fields(invoice_number='IV69/00179'), _hist(), today=TODAY))

class SameTaxTests(unittest.TestCase):
    """买卖方同税号(对抗票 12)不再由防呆拦;没写明方向时照旧停在「方向判不出」(Express 预检 / MR.ERP 方向闸)。"""

    def test_same_tax_passes(self):
        self.assertIsNone(check_document(_fields(seller_tax=VENDOR_TAX, buyer_tax=VENDOR_TAX), _hist(), today=TODAY))

    def test_distinct_tax_passes(self):
        self.assertIsNone(check_document(_fields(), _hist(), today=TODAY))

    def test_one_side_missing_not_flagged(self):
        self.assertIsNone(check_document(_fields(buyer_tax=''), _hist(), today=TODAY))

class CreditNoteTests(unittest.TestCase):

    def test_credit_note_doctype_blocked(self):
        r = check_document(_fields(document_type='credit_note'), _hist(), today=TODAY)
        self.assertEqual(r, 'credit_note')

    def test_credit_note_wording_blocked(self):
        r = check_document(_fields(notes='ใบลดหนี้ อ้างอิงใบกำกับเดิม'), _hist(), today=TODAY)
        self.assertEqual(r, 'credit_note')

class DebitNoteTests(unittest.TestCase):
    """增项通知单（ใบเพิ่มหนี้）：不当普通采购 / 销项写，采购、销售两个方向都停（12-18 7-11 缺口二）。"""

    def test_claude_kind_blocked_although_document_type_is_tax_invoice(self):
        r = check_document(_fields(doc_kind='debit_note'), _hist(), today=TODAY)
        self.assertEqual(r, 'debit_note')

    def test_wording_blocked(self):
        for notes in ('ใบเพิ่มหนี้ อ้างอิง SSIVA10001', 'DEBIT NOTE ref SSIVA10001'):
            self.assertEqual(check_document(_fields(notes=notes), _hist(), today=TODAY), 'debit_note')

    def test_credit_note_still_its_own_reason(self):
        r = check_document(_fields(document_type='credit_note', doc_kind='credit_note'), _hist(), today=TODAY)
        self.assertEqual(r, 'credit_note')

    def test_tax_invoice_kind_passes(self):
        self.assertIsNone(check_document(_fields(doc_kind='tax_invoice'), _hist(), today=TODAY))

    def test_mrerp_gets_its_own_code(self):
        from pearnly_core.mrerp.push import routing
        reason = routing._doc_sanity_reason({'fields': _fields(doc_kind='debit_note'), 'invoice_date': '2025-12-01'},
                                            today=TODAY)
        self.assertEqual(reason, 'mrerp_debit_note')

class DepositTests(unittest.TestCase):
    """押金 / 定金收据照常推(Express、MR.ERP 都照收)。"""

    def test_deposit_item_passes(self):
        self.assertIsNone(check_document(_fields(items=[{'name': 'เงินมัดจำค่าสินค้า (10%)'}]), _hist(), today=TODAY))

    def test_security_deposit_note_passes(self):
        self.assertIsNone(check_document(_fields(notes='เงินประกัน — ยังไม่ส่งมอบ'), _hist(), today=TODAY))

class DateTests(unittest.TestCase):

    def test_ancient_date_blocked(self):
        r = check_document(_fields(), _hist('1970-01-01'), today=TODAY)
        self.assertEqual(r, 'date_implausible')
        r2 = check_document(_fields(), _hist('1999-12-31'), today=TODAY)
        self.assertEqual(r2, 'date_implausible')

    def test_year_2000_boundary_passes(self):
        self.assertIsNone(check_document(_fields(), _hist('2000-01-01'), today=TODAY))

    def test_future_date_blocked(self):
        r = check_document(_fields(), _hist('2026-12-31'), today=TODAY)
        self.assertEqual(r, 'date_future')

    def test_past_date_passes(self):
        self.assertIsNone(check_document(_fields(), _hist('2015-12-31'), today=TODAY))

    def test_reissue_note_passes(self):
        # 补开 / 倒签(ใบแทน)是合法的替代税票,Express、MR.ERP 都照收
        self.assertIsNone(check_document(_fields(notes='ออกใบแทน ณ วันที่ 2568'), _hist('2022-01-05'), today=TODAY))

class TaxIdTests(unittest.TestCase):
    """对方税号不是 13 位照常推(Express 的 TAXID 是 C(15) 自由文本;MR.ERP 建档按原数字写)。"""

    def test_short_party_tax_ids_pass(self):
        for fields in (_fields(seller_tax='01055560123'), _fields(buyer_tax='12345'), _fields(seller_tax='999')):
            self.assertIsNone(check_document(fields, _hist(), today=TODAY))
class FaceStopTests(unittest.TestCase):
    """票面推之前一定停在哪（`face_stop`，12-22）：推送准备、MR.ERP 分流、LINE 出卡同一判据，只把现有的提前，不多拦。"""
    TOTAL = {'subtotal': '100.00', 'vat': '7.00', 'total_amount': '107.00', 'invoice_number': 'IV-1', 'date': '2025-12-01'}

    def flat(self, **over):
        fields = _fields(**{**self.TOTAL, **over})
        return {'fields': fields, 'invoice_date': fields['date'], 'invoice_number': fields['invoice_number'],
                'total_amount': fields['total_amount']}

    def test_each_book_gets_its_own_code_and_an_ordinary_document_does_not_stop(self):
        from pearnly_core.express_rules.push import face_stop
        for over, express, mrerp, kind in (
                ({}, None, None, False),
                ({'doc_kind': 'debit_note'}, 'debit_note', 'mrerp_debit_note', True),
                ({'document_type': 'credit_note'}, 'credit_note', 'mrerp_credit_note', True),
                ({'currency': 'USD'}, 'currency_not_thb:usd', 'mrerp_currency_not_thb:usd', True),
                ({'total_amount': ''}, 'amounts_not_consistent', 'ERR_NO_TOTAL_AMOUNT', False),
                ({'total_amount': '900.00'}, 'amounts_not_consistent', 'ERR_AMOUNTS_NOT_CLOSED', False),
                ({'invoice_number': ''}, 'low_confidence:invoice_no_missing', 'ERR_NO_INVOICE_NO', False),
                ({'date': ''}, 'bad_or_missing_date', 'ERR_NO_INVOICE_DATE', False),
                ({'date': '2026-12-31'}, 'date_future', 'date_future', False)):
            with self.subTest(over=over):
                flat = self.flat(**over)
                self.assertEqual(face_stop.of('express', flat, today=TODAY), express)
                self.assertEqual(face_stop.of('mrerp', flat, today=TODAY), mrerp)
                self.assertEqual((face_stop.by_kind(express), face_stop.by_kind(mrerp)), (kind, kind))
        self.assertIsNone(face_stop.of('', self.flat(currency='USD'), today=TODAY))

    def test_changing_the_document_type_by_hand_drops_the_kind_the_reader_gave(self):
        """【编辑】不能是死路：识别把普通票误判成借项单，人改了单据类型，识别给的种类（``doc_kind``）就不再作数。"""
        from pearnly_core.express_rules.contracts import history
        before = [{'fields': _fields(doc_kind='debit_note')}, {'fields': _fields(doc_kind='debit_note')}]
        edited = [{'fields': _fields(doc_kind='debit_note', document_type='receipt')}, before[1]]
        self.assertEqual(check_document(before[0]['fields'], _hist(), today=TODAY), 'debit_note')
        saved = history.prepare_pages(edited, previous=before)
        self.assertIsNone(check_document(saved[0]['fields'], _hist(), today=TODAY))
        self.assertEqual(saved[1]['fields']['doc_kind'], 'debit_note')  # 没改类型的页不动
        self.assertEqual(history.prepare_pages(before)[0]['fields']['doc_kind'], 'debit_note')  # 识别入库不动


if __name__ == '__main__':
    unittest.main(verbosity=2)
