from io import BytesIO
from urllib.parse import urlsplit

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter, quote_sheetname
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.workbook.defined_name import DefinedName

from applicant_eligibility import APPLICANT_CATEGORY_COLUMN, APPLICANT_COMBINATIONS
from tender_import import (
    AGGREGATOR_COLUMN, APPLICATION_METHOD_COLUMN, APPLICATION_METHODS, BID_BOND_CURRENCIES, DEADLINE_TYPES,
    DOCUMENTS_COLUMN, DOCUMENT_NAMES_COLUMN, IMPORT_COLUMNS,
    ORGANIZATION_TYPE_COLUMN, ORGANIZATION_TYPES,
)
from tender_sectors import SECTOR_COLUMN, SECTORS


def build_tender_workbook(records, *, amendments_only=False):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Opportunities"
    sheet.freeze_panes = "A2"
    sheet.append(IMPORT_COLUMNS)

    for header in sheet[1]:
        header.font = Font(bold=True, color="FFFFFF")
        header.fill = PatternFill(fill_type="solid", fgColor="164237")
        header.alignment = Alignment(wrap_text=True, vertical="center")
        sheet.column_dimensions[header.column_letter].width = max(18, min(34, len(header.value) + 3))
    sheet.row_dimensions[1].height = 30
    for column in ("C", "D"):
        sheet.column_dimensions[column].width = 50

    for row_index, record in enumerate(records, start=2):
        for index, column in enumerate(IMPORT_COLUMNS, start=1):
            value = record[column]
            if value == "":
                continue
            cell = sheet.cell(row=row_index, column=index)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
                if amendments_only and column in (AGGREGATOR_COLUMN, DOCUMENTS_COLUMN, "Tender URL"):
                    target = value.partition("\n")[0].strip()
                    try:
                        link = urlsplit(target)
                    except ValueError:
                        pass
                    else:
                        if link.scheme in {"http", "https"} and link.hostname:
                            cell.hyperlink = target
                            cell.style = "Hyperlink"
                if amendments_only and column in (DOCUMENTS_COLUMN, DOCUMENT_NAMES_COLUMN) and "\n" in value:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
            else:
                cell.value = value
            if column in ("Description", "Description (Arabic)", "Custom Fields"):
                cell.alignment = Alignment(wrap_text=True, vertical="top")

    validations = (
        (ORGANIZATION_TYPE_COLUMN, ORGANIZATION_TYPES),
        ("Deadline Type", DEADLINE_TYPES),
        ("Bid Bond Currency", BID_BOND_CURRENCIES),
        (APPLICATION_METHOD_COLUMN, APPLICATION_METHODS),
    )
    for column, choices in validations:
        validation = DataValidation(
            type="list", formula1=f'"{",".join(choices)}"', allow_blank=True,
            showDropDown=False, showErrorMessage=True, errorStyle="stop",
        )
        validation.errorTitle = f"Invalid {column}"
        validation.error = "Select a value from the list."
        apply_column_validation(sheet, column, validation)

    choices_sheet = workbook.create_sheet("Lists")
    for sector in SECTORS:
        choices_sheet.append((sector,))
    for index, combination in enumerate(APPLICANT_COMBINATIONS, 1):
        choices_sheet.cell(row=index, column=2, value=combination)
    choices_sheet.sheet_state = "hidden"
    applicant_range = f"{quote_sheetname(choices_sheet.title)}!$B$1:$B${len(APPLICANT_COMBINATIONS)}"
    workbook.defined_names.add(DefinedName("TenderApplicantCategories", attr_text=applicant_range))
    applicant_validation = DataValidation(
        type="list", formula1="TenderApplicantCategories", allow_blank=amendments_only,
        showDropDown=False, showErrorMessage=True, errorStyle="stop",
        errorTitle="Invalid Eligible Applicant Category",
        error="Select an approved category or combination from the list.",
    )
    apply_column_validation(sheet, APPLICANT_CATEGORY_COLUMN, applicant_validation)
    sector_range = f"{quote_sheetname(choices_sheet.title)}!$A$1:$A${len(SECTORS)}"
    workbook.defined_names.add(DefinedName("TenderSectors", attr_text=sector_range))
    sector_validation = DataValidation(
        type="list", formula1="TenderSectors", allow_blank=True, showDropDown=False,
        showErrorMessage=False, showInputMessage=True,
        promptTitle="Sectors", prompt="Select one approved sector, or separate multiple sectors with ; and no spaces.",
    )
    apply_column_validation(sheet, SECTOR_COLUMN, sector_validation)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def apply_column_validation(sheet, column, validation):
    letter = get_column_letter(IMPORT_COLUMNS.index(column) + 1)
    sheet.add_data_validation(validation)
    validation.add(f"{letter}2:{letter}{max(1001, sheet.max_row)}")
