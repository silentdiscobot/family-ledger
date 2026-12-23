"""File formats for the transaction ledger. No database or request state."""
import csv
from datetime import date, datetime
from io import BytesIO, StringIO
import re
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


CSV_COLUMNS = ("date", "type", "amount", "category", "account", "member", "note", "to_account", "format")
COLUMNS = {
    "date": "日期", "type": "类型", "amount": "金额", "category": "分类",
    "account": "账户", "to_account": "转入账户", "member": "成员", "note": "备注",
}
KINDS = {"expense": "支出", "income": "收入", "transfer": "转账"}
TYPES = {name: key for key, name in KINDS.items()}
MIME = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class SpreadsheetError(ValueError):
    """A validation error that can be displayed directly to the user."""


def printable(text):
    # Older notes may contain control characters that are illegal in Office XML.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "\ufffd", text)


def csv_text(text):
    if text.startswith(("'", "\t", "\n", "\r")) or text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + text
    return text


def fields(tx):
    return {
        "date": tx["occurred_on"], "type": tx["type"], "amount": f'{tx["amount"]:.2f}',
        "category": tx["category_name"] or "", "account": tx["account_name"],
        "member": tx["member_name"], "note": tx["note"] or "",
        "to_account": (tx["to_account_name"] or "") if tx["type"] == "transfer" else "",
        "format": "ledger-v2", "mode": "普通" if tx.get("affects_balance", 1) else "历史",
    }


def export_csv(records):
    output = StringIO(newline="")
    writer = csv.writer(output)
    columns = CSV_COLUMNS + (("mode",) if any(not r.get("affects_balance", 1) for r in records) else ())
    writer.writerow(columns)
    for tx in records:
        row = fields(tx)
        writer.writerow([csv_text(row[key]) for key in columns])
    return output.getvalue().encode("utf-8-sig")


def export_excel(records):
    book = Workbook()
    sheet = book.active
    sheet.title = "家庭流水"
    sheet.freeze_panes = "A2"
    sheet.sheet_view.showGridLines = False
    columns = COLUMNS.copy()
    if any(not r.get("affects_balance", 1) for r in records):
        columns["mode"] = "记账模式"
    sheet.append(list(columns.values()))
    sheet.row_dimensions[1].height = 26
    for cell, width in zip(sheet[1], (16, 11, 23, 18, 22, 22, 16, 48)):
        sheet.column_dimensions[cell.column_letter].width = width
        cell.font = Font(name="Microsoft YaHei", color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="174A68")
        cell.alignment = Alignment(vertical="center")
    stripe = PatternFill("solid", fgColor="EFF7FB")
    wrapped = Alignment(vertical="center", wrap_text=True)
    for number, tx in enumerate(records, 2):
        row = fields(tx)
        row.update(type=KINDS[row["type"]], date=date.fromisoformat(row["date"]), amount=tx["amount"])
        for index, key in enumerate(columns, 1):
            value = row[key]
            cell = sheet.cell(number, index, printable(value) if isinstance(value, str) else value)
            if isinstance(row[key], str):
                # User-entered text, including "=..." and "#N/A", is never a formula or error.
                cell.data_type = "s"
            if key == "amount":
                cell.number_format = '#,##0.00'
            elif key == "date":
                cell.number_format = "yyyy-mm-dd"
            else:
                cell.alignment = wrapped
            if number % 2 == 0:
                cell.fill = stripe
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{sheet.max_row}"
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


def decode_csv(raw):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("无法识别 CSV 编码，请另存为 UTF-8 或 GBK")


def excel_rows(raw):
    stream = BytesIO(raw)
    book = None
    try:
        with ZipFile(stream) as archive:
            entries = archive.infolist()
            if len(entries) > 1000 or sum(x.file_size for x in entries) > 64 * 1024 * 1024:
                raise SpreadsheetError("Excel 解压后过大，请拆分文件")
        book = load_workbook(stream, read_only=True, keep_links=False)
        sheet = book.worksheets[0]
        # Do not trust dimensions saved by spreadsheet editors.
        sheet.reset_dimensions()
        for number, cells in enumerate(sheet.iter_rows(), 1):
            if any(cell.data_type in ("f", "e") for cell in cells):
                raise SpreadsheetError(f"第 {number} 行含公式或错误值，请在 Excel 中粘贴为数值后再导入")
            values = []
            for cell in cells:
                value = cell.value
                if isinstance(value, datetime):
                    value = value.date()
                values.append("" if value is None else str(value))
            yield number, values
    except SpreadsheetError:
        raise
    except Exception as exc:
        raise ValueError("无法读取 Excel，请检查文件是否损坏、加密或格式不正确") from exc
    finally:
        if book:
            book.close()


def csv_rows(content):
    reader = csv.reader(StringIO(content.lstrip("\ufeff"), newline=""), strict=True)
    try:
        for values in reader:
            yield reader.line_num, values
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行 CSV 格式错误，请检查引号及分隔符") from exc


def read_records(source, excel=False):
    aliases = {label: key for key, label in COLUMNS.items()}
    aliases["记账模式"] = "mode"
    header = None
    for number, values in source:
        if not any(v.strip() for v in values):
            continue
        if header is None:
            header = [aliases.get(v.strip(), v.strip().lower()) for v in values]
            if len(header) != len(set(header)) or not {"date", "type", "amount", "account", "member"}.issubset(header):
                raise ValueError("表头须包含日期、类型、金额、账户、成员，且不能重名。请参考导入模板")
            continue
        if excel and len(values) < len(header):
            values += [""] * (len(header) - len(values))
        if len(values) != len(header):
            raise ValueError(f"第 {number} 行列数与表头不一致")
        row = dict(zip(header, values))
        if not excel and row.get("format") == "ledger-v2":
            row = {k: v.removeprefix("'") for k, v in row.items()}
        kind = row["type"].strip()
        row["type"] = TYPES.get(kind, kind)
        yield number, row
