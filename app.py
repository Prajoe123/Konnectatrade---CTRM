import streamlit as st
from google import genai
import pandas as pd
import datetime
import requests
import hmac
from io import BytesIO
from fpdf import FPDF
from fpdf.fonts import FontFace

# Try importing OpenAI for multi-vendor backup
try:
    from openai import OpenAI
    OPENAI_AVAILABLE = True
except ImportError:
    OPENAI_AVAILABLE = False

st.set_page_config(
    page_title="Konnectatrade - CTRM Operations Center",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --- SECURITY LOGIN GATE ---
def check_app_password():
    configured_pw = st.secrets.get("APP_PASSWORD", "").strip()
    if not configured_pw:
        st.warning("⚠️ Security Notice: Add `APP_PASSWORD = \"your-password\"` in Streamlit Cloud Secrets to lock this dashboard.")
        return True

    if st.session_state.get("authenticated", False):
        return True

    st.title("🔒 Konnectatrade — CTRM Operations Center")
    st.write("Authorized Personnel Only. Please enter your operations password to access the dashboard and databases.")

    with st.form("login_form"):
        entered_pw = st.text_input("Operations Password", type="password", placeholder="Enter password...")
        login_btn = st.form_submit_button("Unlock Dashboard", type="primary")
        if login_btn:
            if hmac.compare_digest(entered_pw, configured_pw):
                st.session_state.authenticated = True
                st.rerun()
            else:
                st.error("Incorrect password. Access denied.")

    return False

if not check_app_password():
    st.stop()

st.title("🌾 Konnectatrade - CTRM Operations Center")
st.write("Commodity Trading & Risk Management | Global Softs, Grains, Rice & Proteins")

# Helper class to standardize AI responses across providers
class AIResponse:
    def __init__(self, text):
        self.text = text

# Multi-Vendor Robust Fallback Engine (Gemini -> OpenAI Backup)
def call_ai_with_failover(prompt):
    if "GEMINI_API_KEY" in st.secrets and st.secrets["GEMINI_API_KEY"]:
        try:
            client = genai.Client(api_key=st.secrets["GEMINI_API_KEY"])
            gemini_models = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
            for model_name in gemini_models:
                try:
                    response = client.models.generate_content(
                        model=model_name,
                        contents=prompt
                    )
                    if response and response.text:
                        return response
                except Exception:
                    continue
        except Exception:
            pass

    if OPENAI_AVAILABLE and "OPENAI_API_KEY" in st.secrets and st.secrets["OPENAI_API_KEY"]:
        try:
            openai_client = OpenAI(api_key=st.secrets["OPENAI_API_KEY"])
            completion = openai_client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}]
            )
            reply_text = completion.choices[0].message.content
            return AIResponse(reply_text)
        except Exception as e:
            raise Exception(f"All AI providers busy. Gemini and OpenAI error: {e}")

    raise Exception("No valid API keys configured in st.secrets (Gemini or OpenAI).")

# Helper function to sanitize special characters for standard PDF fonts
def clean_pdf_text(text):
    return str(text).encode("latin-1", "replace").decode("latin-1")

# Helper function to convert DataFrame to Excel bytes
def convert_df_to_excel(df, sheet_title="Database"):
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_title)
    return output.getvalue()

# Helper to parse YYYY-MM-DD follow-up dates safely
def parse_followup_date(val):
    s = str(val).strip()
    if not s or s.lower() in ["none", "nan", "nat"]:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None

# --- GOOGLE APPS SCRIPT DUAL-TAB BRIDGE (Sheet1 = Buyers, Sellers = Mills & Exporters) ---
BUYER_COLS = ["Name", "Company", "Role", "Category", "Linked Profile", "Status", "Next Follow-Up", "Notes"]
SELLER_COLS = [
    "Company",
    "Contact Name",
    "Role",
    "Country",
    "CNPJ / IEC ID",
    "Commodities",
    "Loading Port",
    "Verification Status",
    "Linked Profile / Email",
    "Deal Stage",
    "Next Follow-Up",
    "Notes"
]

def fetch_sheet_from_webapp(url, token, sheet_name, expected_cols, default_status="Prospecting"):
    resp = requests.get(url, params={"token": token, "sheet": sheet_name}, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("error"):
        raise Exception(f"Apps Script rejected request ({sheet_name}): {data['error']}")
    if not data or len(data) < 1:
        return pd.DataFrame(columns=expected_cols)
    headers = [str(h).strip() for h in data[0]]
    data_rows = data[1:] if len(data) > 1 else []
    df = pd.DataFrame(data_rows, columns=headers)
    for col in expected_cols:
        if col not in df.columns:
            df[col] = default_status if col in ["Status", "Deal Stage"] else ""
    return df[expected_cols].fillna("").astype(str)

def add_row_to_webapp(url, token, sheet_name, row_values):
    resp = requests.post(url, json={"token": token, "sheet": sheet_name, "action": "add", "row": row_values}, timeout=15)
    resp.raise_for_status()
    res_json = resp.json()
    if isinstance(res_json, dict) and res_json.get("error"):
        raise Exception(f"Apps Script rejected write ({sheet_name}): {res_json['error']}")

def sync_all_rows_to_webapp(url, token, sheet_name, cols, df):
    rows_matrix = [cols] + df[cols].fillna("").astype(str).values.tolist()
    resp = requests.post(url, json={"token": token, "sheet": sheet_name, "action": "replace", "rows": rows_matrix}, timeout=15)
    resp.raise_for_status()
    res_json = resp.json()
    if isinstance(res_json, dict) and res_json.get("error"):
        raise Exception(f"Apps Script rejected sync ({sheet_name}): {res_json['error']}")

# Preload both Google Sheet tabs (Sheet1 + Sellers)
webapp_url = st.secrets.get("GSHEET_WEBAPP_URL", "").strip()
webapp_token = st.secrets.get("GSHEET_SECRET_TOKEN", "").strip()
gsheets_connected = False
crm_load_error = None

if webapp_url:
    try:
        if "crm_df" not in st.session_state or st.session_state.get("force_reload_crm", False):
            st.session_state.crm_df = fetch_sheet_from_webapp(webapp_url, webapp_token, "Sheet1", BUYER_COLS, "Prospecting")
            st.session_state.sellers_df = fetch_sheet_from_webapp(webapp_url, webapp_token, "Sellers", SELLER_COLS, "Prospecting")
            st.session_state.force_reload_crm = False
        gsheets_connected = True
    except Exception as e:
        crm_load_error = str(e)

if "crm_df" not in st.session_state:
    st.session_state.crm_df = pd.DataFrame([{
        "Name": "John Doe",
        "Company": "Global Trade Co",
        "Role": "Procurement Manager",
        "Category": "Buyer",
        "Linked Profile": "https://linkedin.com/in/johndoe",
        "Status": "Prospecting",
        "Next Follow-Up": datetime.date.today().strftime("%Y-%m-%d"),
        "Notes": "Interested in ICUMSA 45 Sugar"
    }])
else:
    for col in BUYER_COLS:
        if col not in st.session_state.crm_df.columns:
            st.session_state.crm_df[col] = ""
    st.session_state.crm_df = st.session_state.crm_df[BUYER_COLS]

if "sellers_df" not in st.session_state:
    st.session_state.sellers_df = pd.DataFrame(columns=SELLER_COLS)
else:
    for col in SELLER_COLS:
        if col not in st.session_state.sellers_df.columns:
            st.session_state.sellers_df[col] = ""
    st.session_state.sellers_df = st.session_state.sellers_df[SELLER_COLS]

# Unified Dropdown Helper combining Buyers (Sheet1) + Sellers (Sellers tab)
def get_combined_crm_dropdown_options(buyers_df, sellers_df, prioritize_due=False):
    today_d = datetime.date.today()
    due_entries = []
    other_entries = []

    # 1. Process Buyers (Sheet1)
    for idx, row in buyers_df.iterrows():
        comp = str(row.get("Company", "")).strip()
        name = str(row.get("Name", "")).strip()
        cat = str(row.get("Category", "")).strip() or "Buyer"
        stat = str(row.get("Status", "")).strip()
        if not comp and not name:
            continue

        display_main = f"{comp} — {name}" if (comp and name) else (comp or name)
        badge = ""
        is_due = False

        if prioritize_due and stat != "Contract Signed":
            f_dt = parse_followup_date(row.get("Next Follow-Up", ""))
            if f_dt is not None:
                diff = (today_d - f_dt).days
                if diff > 0:
                    badge = f"🔴 Overdue {diff}d | "
                    is_due = True
                elif diff == 0:
                    badge = "🟠 Due Today | "
                    is_due = True

        label = f"{badge}{display_main} [{cat}]"
        rec_dict = {
            "_source_tab": "Sheet1",
            "_df_idx": idx,
            "Name": name,
            "Company": comp,
            "Role": str(row.get("Role", "")).strip(),
            "Category": cat,
            "Linked Profile": str(row.get("Linked Profile", "")).strip(),
            "Status": stat,
            "Next Follow-Up": str(row.get("Next Follow-Up", "")).strip(),
            "Notes": str(row.get("Notes", "")).strip(),
            "Country": "",
            "RegID": "",
            "Commodities": str(row.get("Notes", "")).strip(),
            "Loading Port": "",
            "Verification": ""
        }
        if is_due:
            due_entries.append((label, rec_dict))
        else:
            other_entries.append((label, rec_dict))

    # 2. Process Sellers / Mills (Sellers tab)
    for idx, row in sellers_df.iterrows():
        comp = str(row.get("Company", "")).strip()
        name = str(row.get("Contact Name", "")).strip()
        country = str(row.get("Country", "")).strip()
        stat = str(row.get("Deal Stage", "")).strip()
        comm = str(row.get("Commodities", "")).strip()
        port = str(row.get("Loading Port", "")).strip()
        verif = str(row.get("Verification Status", "")).strip()
        reg_id = str(row.get("CNPJ / IEC ID", "")).strip()
        notes_raw = str(row.get("Notes", "")).strip()
        if not comp and not name:
            continue

        display_main = f"{comp} — {name}" if (comp and name) else (comp or name)
        badge = ""
        is_due = False

        if prioritize_due and stat != "Contract Signed":
            f_dt = parse_followup_date(row.get("Next Follow-Up", ""))
            if f_dt is not None:
                diff = (today_d - f_dt).days
                if diff > 0:
                    badge = f"🔴 Overdue {diff}d | "
                    is_due = True
                elif diff == 0:
                    badge = "🟠 Due Today | "
                    is_due = True

        tag_str = f"Mill/Seller — {country}" if country else "Mill/Seller"
        label = f"{badge}{display_main} [{tag_str}]"
        combined_notes = " | ".join([x for x in [comm, f"Port: {port}" if port else "", f"Verification: {verif}" if verif else "", notes_raw] if x])

        rec_dict = {
            "_source_tab": "Sellers",
            "_df_idx": idx,
            "Name": name,
            "Company": comp,
            "Role": str(row.get("Role", "")).strip(),
            "Category": tag_str,
            "Linked Profile": str(row.get("Linked Profile / Email", "")).strip(),
            "Status": stat,
            "Next Follow-Up": str(row.get("Next Follow-Up", "")).strip(),
            "Notes": combined_notes,
            "Country": country,
            "RegID": reg_id,
            "Commodities": comm,
            "Loading Port": port,
            "Verification": verif
        }
        if is_due:
            due_entries.append((label, rec_dict))
        else:
            other_entries.append((label, rec_dict))

    ordered = (due_entries + other_entries) if prioritize_due else other_entries
    options = ["— Manual Entry (Do Not Auto-Fill) —"]
    mapping = {}
    for idx_o, (lbl, r_dict) in enumerate(ordered):
        final_lbl = lbl if lbl not in mapping else f"{lbl} (#{idx_o + 1})"
        options.append(final_lbl)
        mapping[final_lbl] = r_dict

    return options, mapping

# Build Branded Commission & Incoterms Breakdown PDF (Tab 5)
def build_commission_breakdown_pdf(
    sheet_ref,
    issue_date,
    deal_commodity,
    counterparty_note,
    supplier_net_price,
    commission_per_mt,
    buyer_gross_price,
    monthly_volume_mt,
    contract_months,
    total_contract_mt,
    monthly_gross_value,
    total_gross_value,
    monthly_total_comm,
    total_contract_comm,
    konnecta_share_pct,
    konnecta_monthly_net,
    konnecta_total_net,
    partner_total_payout,
    base_fob,
    freight_cost,
    insurance_cost,
    total_cif
):
    pdf = FPDF(format="A4")
    pdf.set_margins(15, 14, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(24, 58, 55)
    pdf.rect(15, 14, 180, 20, style="F")
    pdf.set_xy(20, 17.5)
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(0, 7, "KONNECTATRADE", new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(20)
    pdf.set_font("Helvetica", size=8.3)
    pdf.set_text_color(220, 230, 228)
    pdf.cell(0, 4.8, "International Commodity Trade & Brokerage | Dublin, Ireland | www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)

    # Document Title & Reference
    pdf.set_text_color(20, 20, 20)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 6.5, "BROKERAGE COMMISSION, MARGIN & INCOTERMS BREAKDOWN", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=8.6)
    pdf.set_text_color(75, 75, 75)
    pdf.cell(0, 5.2, clean_pdf_text(f"Sheet Ref: {sheet_ref}   |   Date: {issue_date}   |   Currency: USD ($)"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Deal Context Summary Box
    header_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(24, 58, 55))
    dark_green_white_text = FontFace(color=(255, 255, 255), fill_color=(24, 58, 55))
    body_style = FontFace(color=(20, 20, 20), fill_color=(255, 255, 255))
    alt_style = FontFace(color=(20, 20, 20), fill_color=(245, 247, 246))
    highlight_style = FontFace(emphasis="BOLD", color=(24, 58, 55), fill_color=(232, 242, 239))

    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=8.6)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.2
    ) as ctx_tbl:
        ctx_tbl.row(["DEAL & COMMODITY OVERVIEW", "COUNTERPARTY / MANDATE REFERENCE"])
        ctx_tbl.row([
            clean_pdf_text(f"Commodity & Terms: {deal_commodity}\nSchedule: {monthly_volume_mt:,.0f} MT/mo x {contract_months} month(s) = {total_contract_mt:,.0f} Total MT"),
            clean_pdf_text(f"Reference / Counterparty: {counterparty_note or 'Internal Brokerage Worksheet'}\nPrepared By: Konnectatrade Desk (Dublin, Ireland)")
        ], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    pdf.ln(5)

    # Section 1: Pricing, Margin & Commission Schedule
    pdf.set_font("Helvetica", "B", 9.6)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 5.5, "1. DEAL PRICING, MARGIN & COMMISSION PAYOUT SCHEDULE", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    partner_share_pct = 100 - konnecta_share_pct
    partner_monthly_net = monthly_total_comm - konnecta_monthly_net

    econ_rows = [
        ("Supplier / Mill Net Price", f"USD ${supplier_net_price:,.2f} / MT", "Net ex-supplier baseline", False),
        ("Total Brokerage Commission / Markup", f"USD ${commission_per_mt:,.2f} / MT", f"{(commission_per_mt / buyer_gross_price * 100):.2f}% of Gross Quote", False),
        ("Buyer Gross Offer Price", f"USD ${buyer_gross_price:,.2f} / MT", "Delivered to Buyer per FCO/SPA", True),
        ("Monthly Shipment Volume", f"{monthly_volume_mt:,.0f} MT / month", f"Duration: {contract_months} month(s)", False),
        ("Total Contract Volume", f"{total_contract_mt:,.0f} MT", "Excluding optional rollovers", False),
        ("Monthly Gross Invoice Value", f"USD ${monthly_gross_value:,.2f}", "Monthly LC / MT103 settlement", False),
        ("Total Gross Contract Value", f"USD ${total_gross_value:,.2f}", "Full contract face value", True),
        ("Total Commission Pool (All Mandates)", f"USD ${total_contract_comm:,.2f}", f"USD ${monthly_total_comm:,.2f} / month", False),
        (f"Konnectatrade Net Share ({konnecta_share_pct}%)", f"USD ${konnecta_total_net:,.2f}", f"USD ${konnecta_monthly_net:,.2f} / month", True),
        (f"Co-Broker / Mandate Split ({partner_share_pct}%)", f"USD ${partner_total_payout:,.2f}", f"USD ${partner_monthly_net:,.2f} / month", False),
    ]

    pdf.set_font("Helvetica", size=8.5)
    with pdf.table(
        col_widths=(44, 28, 28),
        text_align=("LEFT", "RIGHT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.4
    ) as econ_tbl:
        econ_tbl.row(["Commercial / Commission Metric", "Amount", "Notes / Monthly Equivalent"])
        for idx_e, (m_lbl, m_val, m_note, is_hi) in enumerate(econ_rows):
            if is_hi:
                row_st = highlight_style
            else:
                row_st = alt_style if idx_e % 2 == 1 else body_style
            econ_tbl.row([clean_pdf_text(m_lbl), clean_pdf_text(m_val), clean_pdf_text(m_note)], style=row_st)

    pdf.ln(5)

    # Section 2: Incoterms FOB -> CIF Cost Buildup
    pdf.set_font("Helvetica", "B", 9.6)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 5.5, "2. INCOTERMS 2020 COST BUILDUP (FOB TO CIF REFERENCE)", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)

    inc_rows = [
        ("Base FOB Price (Loaded at Origin Port)", f"USD ${base_fob:,.2f} / MT", "Goods cleared for export on board vessel"),
        ("Ocean Freight Cost", f"USD ${freight_cost:,.2f} / MT", "Main carriage sea freight to destination port"),
        ("Marine Cargo Insurance (ICC Clause A)", f"USD ${insurance_cost:,.2f} / MT", "110% CIF value marine coverage"),
        ("Total Calculated CIF Price", f"USD ${total_cif:,.2f} / MT", "Cost, Insurance & Freight at Destination Port"),
    ]

    pdf.set_font("Helvetica", size=8.5)
    with pdf.table(
        col_widths=(44, 28, 28),
        text_align=("LEFT", "RIGHT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.4
    ) as inc_tbl:
        inc_tbl.row(["Incoterm Cost Component", "Rate ($ / MT)", "Scope Description"])
        for idx_i, (i_lbl, i_val, i_desc) in enumerate(inc_rows):
            r_st = highlight_style if idx_i == len(inc_rows) - 1 else (alt_style if idx_i % 2 == 1 else body_style)
            inc_tbl.row([clean_pdf_text(i_lbl), clean_pdf_text(i_val), clean_pdf_text(i_desc)], style=r_st)

    pdf.ln(4.5)
    pdf.set_font("Helvetica", size=8.2)
    pdf.set_text_color(80, 80, 80)
    footer_note = (
        "Confidential Brokerage Worksheet — Generated by Konnectatrade CTRM Operations Center. "
        "All intermediary commissions are subject to execution of a binding Irrevocable Master Fee Protection Agreement (IMFPA) tied to the underlying SPA."
    )
    pdf.multi_cell(0, 4.3, clean_pdf_text(footer_note))

    return bytes(pdf.output())

# Build 3-in-1 Trade Document PDF (FCO / SCO, LOI, or ICPO)
def build_trade_doc_pdf(
    doc_mode,
    doc_ref,
    issue_date,
    validity_days,
    buyer_company,
    buyer_reg,
    buyer_address,
    buyer_rep,
    buyer_title,
    buyer_passport,
    seller_recipient,
    commodity,
    origin_port,
    packing,
    tolerance_pct,
    monthly_mt,
    contract_months,
    unit_price,
    incoterm_q,
    destination_port,
    payment_term,
    perf_bond,
    procedures_text,
    bank_name,
    bank_address,
    bank_swift,
    bank_account,
    bank_officer,
    allow_soft_probe
):
    total_mt = monthly_mt * contract_months
    total_val = total_mt * unit_price

    pdf = FPDF(format="A4")
    pdf.set_margins(15, 14, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(24, 58, 55)
    pdf.rect(15, 14, 180, 20, style="F")
    pdf.set_xy(20, 17.5)
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(255, 255, 255)
    if doc_mode in ["Full Corporate Offer (FCO)", "Soft Corporate Offer (SCO)"]:
        pdf.cell(0, 7, "KONNECTATRADE", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(20)
        pdf.set_font("Helvetica", size=8.3)
        pdf.set_text_color(220, 230, 228)
        pdf.cell(0, 4.8, "International Commodity Trade & Brokerage | Dublin, Ireland | www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.cell(0, 7, clean_pdf_text(buyer_company.upper() if buyer_company.strip() else "BUYER CORPORATE LETTERHEAD"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(20)
        pdf.set_font("Helvetica", size=8.3)
        pdf.set_text_color(220, 230, 228)
        sub_line = f"Reg. No.: {buyer_reg or 'On File'}  |  {buyer_address or 'Corporate Procurement Division'}"
        pdf.cell(0, 4.8, clean_pdf_text(sub_line), new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)

    # Document Title
    title_map = {
        "Full Corporate Offer (FCO)": "FULL CORPORATE OFFER (FCO)",
        "Soft Corporate Offer (SCO)": "SOFT CORPORATE OFFER (SCO)",
        "Buyer Letter of Intent (LOI)": "LETTER OF INTENT (LOI) — COMMERCIAL INQUIRY",
        "Irrevocable Corporate Purchase Order (ICPO)": "IRREVOCABLE CORPORATE PURCHASE ORDER (ICPO)"
    }
    pdf.set_text_color(20, 20, 20)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 6.5, clean_pdf_text(title_map[doc_mode]), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=8.8)
    pdf.set_text_color(75, 75, 75)
    pdf.cell(0, 5.2, clean_pdf_text(f"Document Ref: {doc_ref}   |   Date: {issue_date}   |   Validity: {validity_days} Banking Days"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # Recipient / Counterparty Box
    header_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(24, 58, 55))
    dark_green_white_text = FontFace(color=(255, 255, 255), fill_color=(24, 58, 55))
    body_style = FontFace(color=(20, 20, 20), fill_color=(255, 255, 255))
    alt_style = FontFace(color=(20, 20, 20), fill_color=(245, 247, 246))

    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=8.6)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.0
    ) as party_tbl:
        if doc_mode in ["Full Corporate Offer (FCO)", "Soft Corporate Offer (SCO)"]:
            party_tbl.row(["ISSUED BY (SELLER / MANDATE)", "ISSUED TO (BUYER)"])
            party_tbl.row([
                clean_pdf_text("Entity: Konnectatrade (Facilitator / Mandate)\nOrigin Desk: Dublin, Ireland\nContact: info@konnectatrade.com\nRules: ICC Incoterms 2020 & UCP 600"),
                clean_pdf_text(f"Company: {buyer_company}\nReg. No.: {buyer_reg or 'Provided in CIS'}\nAddress: {buyer_address}\nAttn: {buyer_rep} ({buyer_title})")
            ], style=dark_green_white_text)
        else:
            party_tbl.row(["ISSUED BY (BUYER KYC / CIS)", "ADDRESSED TO (SELLER / FACILITATOR)"])
            party_tbl.row([
                clean_pdf_text(f"Company: {buyer_company}\nReg. No.: {buyer_reg or 'Provided in CIS'}\nAddress: {buyer_address}\nSignatory: {buyer_rep} ({buyer_title})\nPassport / ID Ref: {buyer_passport or 'Attached in CIS'}"),
                clean_pdf_text(f"To: {seller_recipient}\nVia Facilitator: Konnectatrade (Dublin, Ireland)\nEmail: info@konnectatrade.com\nRules: ICC Incoterms 2020 & UCP 600")
            ], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    pdf.ln(4)

    # Opening Declaration
    pdf.set_font("Helvetica", size=8.7)
    pdf.set_text_color(30, 30, 30)
    if doc_mode == "Full Corporate Offer (FCO)":
        decl = f"We, Konnectatrade, on behalf of our verified Supplier/Mill, confirm with full corporate responsibility that we are ready, willing, and able to supply and deliver the commodity below subject to execution of a formal Sales & Purchase Agreement (SPA):"
    elif doc_mode == "Soft Corporate Offer (SCO)":
        decl = f"We, Konnectatrade, hereby present this non-binding Soft Corporate Offer (SCO) outlining indicative pricing and supply parameters, subject to Buyer's ICPO + CIS/KYC verification and final Mill allocation confirmation:"
    elif doc_mode == "Buyer Letter of Intent (LOI)":
        decl = f"We, {buyer_company}, hereby submit this good-faith Letter of Intent (LOI) confirming our commercial interest and financial readiness to purchase the commodity detailed below, subject to receipt of an acceptable FCO/SCO and execution of a mutually agreed SPA:"
    else:
        decl = f"We, {buyer_company}, acting through our duly authorized corporate officer, hereby issue this Irrevocable Corporate Purchase Order (ICPO) under UCP 600 and Incoterms 2020 rules, confirming with full legal and corporate responsibility that we are ready, willing, and able to purchase the following commodity:"
    pdf.multi_cell(0, 4.6, clean_pdf_text(decl))
    pdf.ln(3)

    # Commercial Terms Table
    schedule_str = f"{monthly_mt:,.0f} MT / month x {contract_months} month(s) = {total_mt:,.0f} Total MT (+/- {tolerance_pct}%)" if contract_months > 1 else f"{monthly_mt:,.0f} MT Spot Shipment (+/- {tolerance_pct}%)"
    price_label = "Target / Indicative Price" if doc_mode == "Buyer Letter of Intent (LOI)" else "Offered / Contract Price"
    val_label = "Estimated Total Value" if doc_mode == "Buyer Letter of Intent (LOI)" else "Total Contract Value"

    spec_rows = [
        ("Commodity & Specification", clean_pdf_text(commodity)),
        ("Origin / Loading Port", clean_pdf_text(origin_port)),
        ("Packaging", clean_pdf_text(packing)),
        ("Quantity & Delivery Schedule", clean_pdf_text(schedule_str)),
        ("Delivery Terms (Incoterm)", clean_pdf_text(f"{incoterm_q} — {destination_port}")),
        (price_label, f"USD ${unit_price:,.2f} / MT"),
        (val_label, f"USD ${total_val:,.2f}"),
        ("Payment Instrument", clean_pdf_text(payment_term)),
        ("Performance Bond", clean_pdf_text(perf_bond)),
        ("Inspection", "SGS / Bureau Veritas for Quality & Quantity at Loading Port (Seller's Expense)"),
    ]

    pdf.set_font("Helvetica", size=8.5)
    with pdf.table(
        col_widths=(36, 64),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.2
    ) as spec_tbl:
        spec_tbl.row(["Commercial Parameter", "Terms & Specifications"])
        for idx_r, (p_name, p_val) in enumerate(spec_rows):
            r_style = alt_style if idx_r % 2 == 1 else body_style
            spec_tbl.row([p_name, p_val], style=r_style)

    pdf.ln(3.5)

    # Buyer Banking Coordinates & Soft Probe (Shown on ICPO)
    if doc_mode == "Irrevocable Corporate Purchase Order (ICPO)":
        pdf.set_font("Helvetica", "B", 9.3)
        pdf.set_text_color(24, 58, 55)
        pdf.cell(0, 5.2, "BUYER ISSUING BANK COORDINATES & SOFT PROBE AUTHORIZATION", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=8.4)
        with pdf.table(
            col_widths=(50, 50),
            text_align=("LEFT", "LEFT"),
            headings_style=header_style,
            borders_layout="ALL",
            line_height=5.0
        ) as bank_tbl:
            bank_tbl.row(["ISSUING BANK DETAILS", "ACCOUNT & COMPLIANCE OFFICER"])
            bank_tbl.row([
                clean_pdf_text(f"Bank Name: {bank_name}\nBank Address: {bank_address}\nSWIFT / BIC Code: {bank_swift}"),
                clean_pdf_text(f"Account Name: {buyer_company}\nIBAN / Account No.: {bank_account}\nBank Officer / Tel: {bank_officer}")
            ], style=body_style)
        pdf.ln(2.5)
        if allow_soft_probe:
            pdf.set_font("Helvetica", size=8.4)
            pdf.set_text_color(35, 35, 35)
            probe_txt = f"Soft Probe Authorization: Buyer hereby authorizes Seller and Seller's nominated bank to conduct a bank-to-bank capability inquiry ('Soft Probe') with Buyer's issuing bank named above strictly to verify financial readiness for this transaction."
            pdf.multi_cell(0, 4.4, clean_pdf_text(probe_txt))
            pdf.ln(2.5)

    # Transaction Procedures & Legal Notes
    pdf.set_font("Helvetica", "B", 9.3)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 5.2, "TRANSACTION PROCEDURES & GOVERNING CONDITIONS", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=8.4)
    pdf.set_text_color(35, 35, 35)
    if doc_mode == "Buyer Letter of Intent (LOI)":
        legal_note = (
            f"1. Non-Binding Good-Faith Inquiry: This Letter of Intent is a non-binding expression of commercial interest valid for {validity_days} banking days and creates no binding purchase obligation until a formal Sales & Purchase Agreement (SPA) is executed by both principals.\n"
            "2. Intermediary & Confidentiality Protection: All introductions and pricing disclosed pursuant to this LOI are protected under ICC Pub. No. 769 non-circumvention and non-disclosure principles."
        )
    else:
        legal_note = (
            f"{procedures_text.strip()}\n"
            f"- Validity & Exclusivity: Valid for {validity_days} banking days from issuance. All intermediary/mandate commissions are protected via an Irrevocable Master Fee Protection Agreement (IMFPA) tied to the SPA."
        )
    pdf.multi_cell(0, 4.4, clean_pdf_text(legal_note))
    pdf.ln(4)

    # Signature Block (Dark Green + Crisp White Font)
    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=8.5)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.2
    ) as sig_tbl:
        if doc_mode in ["Full Corporate Offer (FCO)", "Soft Corporate Offer (SCO)"]:
            sig_tbl.row(["ISSUED & SIGNED BY (KONNECTATRADE)", "ACKNOWLEDGED & ACCEPTED BY (BUYER)"])
            sig_tbl.row([
                clean_pdf_text(f"Entity: Konnectatrade (Dublin, Ireland)\nName: Jose Francis\nTitle: Founder / Managing Director\n\nSignature & Seal: _______________________\nDate: {issue_date}"),
                clean_pdf_text(f"Entity: {buyer_company}\nName: {buyer_rep}\nTitle: {buyer_title}\n\nSignature & Seal: _______________________\nDate: ___________________________________")
            ], style=dark_green_white_text)
        else:
            sig_tbl.row(["EXECUTED & SEALED BY (BUYER)", "RECEIVED & ACKNOWLEDGED BY (FACILITATOR)"])
            sig_tbl.row([
                clean_pdf_text(f"Entity: {buyer_company} ({buyer_reg or 'CIS On File'})\nName: {buyer_rep}\nTitle: {buyer_title}\n\nSignature & Corporate Seal: ________________\nDate: {issue_date}"),
                clean_pdf_text(f"Entity: Konnectatrade (Dublin, Ireland)\nName: Jose Francis\nTitle: Founder / Managing Director\n\nSignature & Seal: _______________________\nDate: ___________________________________")
            ], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    return bytes(pdf.output())

# Build Upgraded ICC Pub. No. 769 NCNDA / IMFPA PDF with Multi-Group Paymaster Splits, Notary & Bank Endorsement
def build_agreement_pdf(
    doc_type,
    agreement_ref,
    transaction_code,
    spa_ref,
    effective_date,
    payor_role,
    party_a_reg,
    party_a_address,
    party_a_rep,
    party_a_id,
    party_b_company,
    party_b_reg,
    party_b_address,
    party_b_rep,
    party_b_role,
    party_b_id,
    party_b_country,
    party_b_email,
    commodity_desc,
    origin_port_agr,
    delivery_port_agr,
    monthly_qty_mt,
    contract_months_agr,
    total_qty_mt,
    gross_price_mt,
    net_price_mt,
    total_comm_mt,
    paymaster_groups,
    governing_law,
    validity_years,
    include_notary,
    include_bank_endorsement
):
    pdf = FPDF(format="A4")
    pdf.set_margins(15, 14, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(24, 58, 55)
    pdf.rect(15, 14, 180, 20, style="F")
    pdf.set_xy(20, 17.5)
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(0, 7, "KONNECTATRADE", new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(20)
    pdf.set_font("Helvetica", size=8.3)
    pdf.set_text_color(220, 230, 228)
    pdf.cell(0, 4.8, "International Commodity Trade & Brokerage | Dublin, Ireland | www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(8)

    # Document Heading
    if doc_type == "NCNDA (Non-Circumvention & Non-Disclosure Agreement)":
        title_text = "NON-CIRCUMVENTION & NON-DISCLOSURE AGREEMENT (NCNDA)"
    elif doc_type == "IMFPA (Irrevocable Master Fee Protection Agreement)":
        title_text = "IRREVOCABLE MASTER FEE PROTECTION AGREEMENT (IMFPA)"
    else:
        title_text = "MASTER NCNDA & IRREVOCABLE FEE PROTECTION AGREEMENT (NCNDA / IMFPA)"

    pdf.set_text_color(20, 20, 20)
    pdf.set_font("Helvetica", "B", 11.2)
    pdf.multi_cell(0, 5.8, clean_pdf_text(title_text))

    pdf.set_font("Helvetica", size=8.5)
    pdf.set_text_color(75, 75, 75)
    meta_line = f"Agreement Ref: {agreement_ref}  |  Transaction Code: {transaction_code}  |  SPA Ref: {spa_ref or 'To Be Assigned'}  |  Date: {effective_date}"
    pdf.cell(0, 5.2, clean_pdf_text(meta_line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2.5)

    # Parties Summary Table (Dark Green Background + Crisp White Font)
    header_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(24, 58, 55))
    dark_green_white_text = FontFace(color=(255, 255, 255), fill_color=(24, 58, 55))
    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=8.5)

    party_a_text = (
        f"Company: Konnectatrade\n"
        f"Reg. No.: {party_a_reg or 'Ireland Registered'}\n"
        f"Address: {party_a_address}\n"
        f"Signatory: {party_a_rep} (Founder / Managing Director)\n"
        f"ID / Passport Ref: {party_a_id or 'On File for Bank KYC'}\n"
        f"Email / Web: info@konnectatrade.com | www.konnectatrade.com"
    )
    party_b_text = (
        f"Company: {party_b_company}\n"
        f"Reg. No.: {party_b_reg or 'Provided in Corporate CIS'}\n"
        f"Address: {party_b_address or party_b_country}\n"
        f"Signatory: {party_b_rep} ({party_b_role})\n"
        f"ID / Passport Ref: {party_b_id or 'Provided in Corporate CIS'}\n"
        f"Email: {party_b_email}"
    )

    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.2
    ) as table:
        table.row(["PARTY A (OCCASIONAL INTERMEDIARY / BENEFICIARY)", f"PARTY B ({payor_role.upper()})"])
        table.row([clean_pdf_text(party_a_text), clean_pdf_text(party_b_text)], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    pdf.ln(4.5)

    # Section 1: Transaction Scope & Commercial Schedule
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 5.2, "1. TRANSACTION SCHEDULE & INDEPENDENT INTERMEDIARY ROLE (ICC PUB. NO. 769)", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=8.6)
    pdf.set_text_color(35, 35, 35)
    total_commission_usd = total_qty_mt * total_comm_mt
    scope_lines = [
        f"- Commodity & Specification: {commodity_desc}  |  Origin: {origin_port_agr}  |  Delivery: {delivery_port_agr}",
        f"- Contract Schedule: {monthly_qty_mt:,.2f} MT/month x {contract_months_agr} month(s) = {total_qty_mt:,.2f} Total MT (including all rollovers & extensions)",
    ]
    if "IMFPA" in doc_type:
        scope_lines.append(f"- Pricing & Fee Structure: Gross USD ${gross_price_mt:,.2f}/MT | Net USD ${net_price_mt:,.2f}/MT | Total Protected Commission: USD ${total_comm_mt:,.2f}/MT (Total Fee: USD ${total_commission_usd:,.2f})")
    scope_lines.append("- Independent Role: Konnectatrade acts strictly as an occasional, non-exclusive deal-by-deal intermediary aligned with ICC Model Occasional Intermediary Contract (ICC Publication No. 769) principles. Nothing herein creates a permanent commercial agency, partnership, or joint venture.")
    pdf.multi_cell(0, 4.5, clean_pdf_text("\n".join(scope_lines)))
    pdf.ln(3)

    # Section 2: NCNDA Clauses
    sec_counter = 2
    if "NCNDA" in doc_type:
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(24, 58, 55)
        pdf.cell(0, 5.2, f"{sec_counter}. NON-CIRCUMVENTION, NON-DISCLOSURE & REMEDIES", new_x="LMARGIN", new_y="NEXT")
        sec_counter += 1
        pdf.set_font("Helvetica", size=8.6)
        pdf.set_text_color(35, 35, 35)
        ncnda_body = (
            f"a) Protected Introductions & Carve-Out: Each Party irrevocably agrees not to directly or indirectly contact, solicit, negotiate with, or enter into any transaction with any buyer, seller, mill, refinery, investor, funding source, or mandate first introduced in writing (including via timestamped email or document) by the other Party for a period of {validity_years} years from the Effective Date. This restriction excludes counterparties with whom the receiving Party proves by written pre-existing records an active direct trading relationship prior to introduction.\n"
            "b) Strict Confidentiality: All Soft/Full Corporate Offers (SCO/FCO), pricing formulas, mill allocations, KYC/CIS packages, and banking coordinates exchanged between the Parties are strictly confidential and shall not be disclosed to third parties except on a need-to-know bank compliance basis.\n"
            "c) Affiliates, Subsidiaries & Shell Entities Bound: This Agreement binds each Party's parent companies, subsidiaries, affiliates, stockholders, directors, officers, agents, mandates, and assigns. Transacting through any affiliated or third-party entity to bypass the Introducing Party constitutes an actionable breach.\n"
            "d) Liquidated Damages for Circumvention: Upon proven circumvention, the breaching Party shall pay the Introducing Party liquidated damages equal to 100% of the full commission/fee that would have been earned on the circumvented transaction and all rollovers thereof, plus all reasonable legal and arbitration recovery costs."
        )
        pdf.multi_cell(0, 4.5, clean_pdf_text(ncnda_body))
        pdf.ln(3)

    # Section 3: IMFPA Clauses + Multi-Group Paymaster Allocation Table
    if "IMFPA" in doc_type:
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_text_color(24, 58, 55)
        pdf.cell(0, 5.2, f"{sec_counter}. IRREVOCABLE MASTER FEE PROTECTION & PAYMASTER ALLOCATION", new_x="LMARGIN", new_y="NEXT")
        sec_counter += 1
        pdf.set_font("Helvetica", size=8.6)
        pdf.set_text_color(35, 35, 35)
        imfpa_body = (
            f"a) Irrevocable Pay Order: The designated Payor ({payor_role}) irrevocably and unconditionally undertakes to pay the Beneficiaries/Paymasters listed below a total commission of USD ${total_comm_mt:,.2f} per Metric Ton delivered and settled under Transaction Code {transaction_code} (SPA Ref: {spa_ref or 'As Issued'}).\n"
            "b) Simultaneous SWIFT MT103 Settlement: All commission disbursements shall be remitted automatically via SWIFT MT103 wire transfer within five (5) banking days of drawdown/settlement of each tranche Letter of Credit (DLC/SBLC) or TT payment, free of any set-off or deduction. All receiving bank charges are borne by each respective account beneficiary.\n"
            "c) Rollovers, Divisibility & Compliance Wire Reference: This IMFPA is irrevocable, assignable, and applies automatically to all contract extensions, rollovers, and repeat orders between the introduced Buyer and Seller. Wire instructions shall state: \"Commission settlement under SPA Ref " + (spa_ref or transaction_code) + " - Irrevocable Fee Protection Payment (Clean, cleared funds of non-criminal origin).\""
        )
        pdf.multi_cell(0, 4.5, clean_pdf_text(imfpa_body))
        pdf.ln(3)

        # Multi-Group Paymaster Table
        active_groups = [g for g in paymaster_groups if g["rate_mt"] > 0]
        if active_groups:
            body_style = FontFace(color=(20, 20, 20), fill_color=(255, 255, 255))
            alt_style = FontFace(color=(20, 20, 20), fill_color=(245, 247, 246))
            pdf.set_font("Helvetica", size=8.2)
            with pdf.table(
                col_widths=(26, 26, 14, 16, 18),
                text_align=("LEFT", "LEFT", "RIGHT", "RIGHT", "LEFT"),
                headings_style=header_style,
                borders_layout="ALL",
                line_height=5.0
            ) as pm_table:
                pm_table.row(["Side / Group Role", "Beneficiary / Paymaster", "Rate ($/MT)", "Total Est. (USD)", "Bank & SWIFT / Account"])
                for idx_g, grp in enumerate(active_groups):
                    grp_total = grp["rate_mt"] * total_qty_mt
                    bank_summary = f"{grp['bank_name']} | SWIFT: {grp['swift']} | Acct: {grp['account']}"
                    row_style = alt_style if idx_g % 2 == 1 else body_style
                    pm_table.row([
                        clean_pdf_text(grp["role_label"]),
                        clean_pdf_text(grp["beneficiary"]),
                        f"${grp['rate_mt']:,.2f}",
                        f"${grp_total:,.2f}",
                        clean_pdf_text(bank_summary)
                    ], style=row_style)
            pdf.ln(3.5)

    # Section 4: Non-Principal Liability Shield, Authority & Governing Law
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 5.2, f"{sec_counter}. LIMITATION OF LIABILITY, AUTHORITY & ARBITRATION", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=8.6)
    pdf.set_text_color(35, 35, 35)
    law_body = (
        f"a) Non-Principal Liability Shield: All named Intermediaries, Mandates, and Facilitators (including Konnectatrade and its officers/directors) act strictly as independent intermediaries and bear zero liability under contract, tort, strict liability, or equity for any default, cargo quality dispute, vessel delay, or non-payment by Seller or Buyer, nor for any indirect or consequential loss of profit.\n"
        f"b) Severability & Electronic Execution: If any provision is held invalid under any law, the remaining provisions remain fully enforceable. Signed copies transmitted electronically (PDF/email) or in counterparts shall be deemed valid and binding originals.\n"
        f"c) Governing Law & ICC Arbitration: This Agreement is governed by the laws of {governing_law}. Any dispute arising out of or in connection with this Agreement shall be finally settled under the Rules of Arbitration of the International Chamber of Commerce (ICC) by one or more arbitrators appointed in accordance with said Rules."
    )
    pdf.multi_cell(0, 4.5, clean_pdf_text(law_body))
    pdf.ln(4.5)

    # Signature Blocks (Dark Green Background + Crisp White Font)
    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=8.5)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=5.2
    ) as sig_table:
        sig_table.row(["ACCEPTED & SIGNED FOR PARTY A (BENEFICIARY)", f"ACCEPTED & SIGNED FOR PARTY B ({payor_role.upper()})"])
        sig_table.row([
            clean_pdf_text(f"Entity: Konnectatrade ({party_a_reg or 'Ireland'})\nName: {party_a_rep}\nTitle: Founder / Managing Director\n\nSignature & Seal: _______________________\nDate: {effective_date}"),
            clean_pdf_text(f"Entity: {party_b_company} ({party_b_reg or party_b_country})\nName: {party_b_rep}\nTitle: {party_b_role}\n\nSignature & Seal: _______________________\nDate: ___________________________________")
        ], style=dark_green_white_text)

    # Optional Notary Public & Bank Officer Endorsement Blocks (for IMFPA lodgment)
    if "IMFPA" in doc_type and (include_notary or include_bank_endorsement):
        pdf.ln(3.5)
        if include_notary and include_bank_endorsement:
            with pdf.table(
                col_widths=(50, 50),
                text_align=("LEFT", "LEFT"),
                headings_style=header_style,
                borders_layout="ALL",
                line_height=4.8
            ) as end_table:
                end_table.row(["NOTARY PUBLIC ACKNOWLEDGMENT", "PAYOR BANK / PAYMASTER ENDORSEMENT"])
                end_table.row([
                    clean_pdf_text(
                        "On this ____ day of ____________, 20____, before me, the undersigned Notary Public, personally appeared the legal representative of the Payor who executed this IMFPA as their free corporate act and deed.\n"
                        "Notary Public: __________________________\n"
                        "Commission Expires: ________  [NOTARY SEAL]"
                    ),
                    clean_pdf_text(
                        f"This Irrevocable Payment Order (Ref: {agreement_ref}) has been lodged with us and will be executed via SWIFT MT103 upon SPA drawdown.\n"
                        "Bank Officer Name & ID: _____________________\n"
                        "Bank Name & SWIFT: _______________________\n"
                        "Signature & Bank Stamp: ________ Date: ______"
                    )
                ], style=dark_green_white_text)
        elif include_notary:
            with pdf.table(
                col_widths=(100,),
                text_align=("LEFT",),
                headings_style=header_style,
                borders_layout="ALL",
                line_height=4.8
            ) as end_table:
                end_table.row(["NOTARY PUBLIC ACKNOWLEDGMENT"])
                end_table.row([
                    clean_pdf_text(
                        "On this ____ day of ____________, 20____, before me, the undersigned Notary Public, personally appeared the legal representative of the Payor who executed this IMFPA as their free corporate act and deed.\n"
                        "Notary Public: ______________________________   Commission Expires: ______________   [NOTARY SEAL]"
                    )
                ], style=dark_green_white_text)
        elif include_bank_endorsement:
            with pdf.table(
                col_widths=(100,),
                text_align=("LEFT",),
                headings_style=header_style,
                borders_layout="ALL",
                line_height=4.8
            ) as end_table:
                end_table.row(["PAYOR BANK / PAYMASTER ACKNOWLEDGMENT & ENDORSEMENT"])
                end_table.row([
                    clean_pdf_text(
                        f"This Irrevocable Payment Order (Ref: {agreement_ref} | Transaction Code: {transaction_code}) has been lodged with us and will be executed via SWIFT MT103 upon SPA drawdown.\n"
                        "Bank Officer Name & Title: __________________________   Officer PIN / ID: __________________\n"
                        "Bank Name & SWIFT: _______________________________   Signature & Stamp: ________________"
                    )
                ], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    return bytes(pdf.output())

# Sidebar System Status & Quick Catalog Reference
with st.sidebar:
    if st.session_state.get("authenticated", False):
        if st.button("🔒 Lock / Log Out", use_container_width=True):
            st.session_state.authenticated = False
            st.rerun()
        st.markdown("---")

    st.header("⚙️ System Status")
    gemini_ok = "GEMINI_API_KEY" in st.secrets and st.secrets["GEMINI_API_KEY"]
    openai_ok = OPENAI_AVAILABLE and "OPENAI_API_KEY" in st.secrets and st.secrets["OPENAI_API_KEY"]
    pw_ok = bool(st.secrets.get("APP_PASSWORD", "").strip())
    
    if pw_ok:
        st.success("Dashboard Lock: Active")
    else:
        st.warning("Dashboard Lock: Set APP_PASSWORD")

    if gemini_ok:
        st.success("Gemini API: Ready (Primary)")
    else:
        st.warning("Gemini API: Not Configured")

    if openai_ok:
        st.success("OpenAI API: Ready (Backup)")
    else:
        st.info("OpenAI API: Optional Backup")

    if gsheets_connected and webapp_token:
        st.success(f"CRM Bridge: Buyers ({len(st.session_state.crm_df)}) | Sellers ({len(st.session_state.sellers_df)})")
    elif gsheets_connected:
        st.warning("CRM Bridge: Add GSHEET_SECRET_TOKEN")
    elif webapp_url:
        st.warning("CRM Bridge: Check URL / Token")
    else:
        st.warning("Google Sheets CRM: Add Web App URL")
        
    st.markdown("---")
    st.markdown("### 📋 Active Portfolio Categories")
    st.markdown("- **Sugar:** ICUMSA 45, ICUMSA 150, Refined Granulated, Brown, Organic")
    st.markdown("- **Grains & Oilseeds:** GMO/Non-GMO Soybeans, Yellow Corn")
    st.markdown("- **Rice:** Basmati (1121, 1509, Sharbati, US), Non-Basmati (Sona Masoori, Ponni, Samba, Matta, Idly, Kaima, Swarna), US Long-Grain, Calrose, Jasmine")
    st.markdown("- **Proteins:** Frozen Chicken, Beef & Pork")

# Comprehensive Multi-Tab Dashboard Structure
tab1, tab2, tab3, tab4, tab5, tab6, tab7 = st.tabs([
    "📊 Market Intelligence", 
    "✍️ Outreach & Follow-Up", 
    "📄 Trade Docs: FCO / LOI / ICPO", 
    "📇 Buyers & Sellers CRM", 
    "💰 Commission & Incoterms", 
    "📜 NCNDA / IMFPA", 
    "🔑 API Diagnostic"
])

# --- TAB 1: MARKET INTELLIGENCE ---
with tab1:
    st.header("Agricultural Commodity Market Intelligence")
    st.write("Generate real-time AI market analysis, price drivers, and trade structuring insights.")

    col1, col2 = st.columns(2)

    with col1:
        commodity_category = st.selectbox(
            "Select Commodity Category",
            ["Sugar Varieties", "Rice Varieties", "Grains & Oilseeds", "Frozen Meats"],
            key="cat_select"
        )

        if commodity_category == "Sugar Varieties":
            selected_commodity = st.selectbox(
                "Select Sugar Type",
                [
                    "Refined White Sugar (ICUMSA 45)",
                    "Crystal Sugar (ICUMSA 150)",
                    "Refined Granulated Sugar (Açúcar Refinado)",
                    "Brown Sugar (Açúcar Mascavo)",
                    "Organic Sugar (Açúcar Orgânico)"
                ],
                key="sugar_select"
            )
        elif commodity_category == "Rice Varieties":
            selected_commodity = st.selectbox(
                "Select Rice Variety",
                [
                    "Pusa Basmati 1121",
                    "Pusa Basmati 1509",
                    "Sharbati Basmati",
                    "Sona Masoori",
                    "Ponni (Raw & Boiled)",
                    "Jeera Samba / Seeraga Samba",
                    "Palakkad Matta (Rose Matta)",
                    "Idly Rice",
                    "Jeerakasala / Kaima",
                    "Swarna",
                    "Carolina Gold",
                    "Charleston Gold",
                    "Standard Long-Grain White Rice",
                    "Calrose Rice",
                    "U.S. Basmati & Texmati",
                    "U.S. Jasmine"
                ],
                key="rice_select"
            )
        elif commodity_category == "Grains & Oilseeds":
            selected_commodity = st.selectbox(
                "Select Grain / Oilseed",
                ["GMO Soybeans", "Non-GMO Soybeans", "Yellow Corn"],
                key="grain_select"
            )
        else:
            selected_commodity = st.selectbox(
                "Select Protein Product",
                ["Frozen Chicken Products", "Frozen Beef Products", "Frozen Pork Products"],
                key="protein_select"
            )

    with col2:
        analysis_focus = st.selectbox(
            "Analysis Focus",
            [
                "Global Supply & Demand Outlook",
                "Price Volatility & Risk Assessment",
                "Logistics & Shipping Cost Factors",
                "Contract & Trade Terms Recommendations"
            ],
            key="focus_select"
        )

    user_query = st.text_area(
        "Specific Trade Question or Market Condition (Optional)",
        placeholder="e.g., Evaluate CIF freight cost impact from origin ports or current export quota pressures.",
        key="market_query"
    )

    if st.button("Generate AI Market Intelligence", key="btn_market"):
        with st.spinner("Compiling market intelligence via multi-vendor failover..."):
            try:
                prompt = f"""
                You are an expert senior commodity trading analyst and risk manager specializing in international agricultural trade.
                
                Provide a concise, professional commodity market intelligence brief for:
- Commodity: {selected_commodity}
- Focus: {analysis_focus}
- Note: {user_query if user_query else 'General overview'}

                Structure your response clearly with:
1. Market Outlook & Sentiment
2. Key Price Drivers & Supply Factors
3. Risk & Hedging Summary
4. Trade Structuring & Incoterm Advice (FOB/CIF, Payment terms like L/C at sight)
                """

                response = call_ai_with_failover(prompt)

                st.success("Analysis generated successfully!")
                st.markdown("---")
                st.markdown(response.text)

            except Exception as e:
                st.error(f"Connection failed: {e}")

# --- TAB 2: BUYER & SELLER OUTREACH & FOLLOW-UP MESSAGING ---
with tab2:
    st.header("AI Buyer & Mill Outreach Messaging")
    st.write("Pick any due buyer (**Sheet1**) or verified mill/exporter (**Sellers** tab) from your Google Sheet to auto-draft tailored outreach or follow-up messages.")

    crm_opts_m, crm_map_m = get_combined_crm_dropdown_options(st.session_state.crm_df, st.session_state.sellers_df, prioritize_due=True)
    selected_crm_m = st.selectbox(
        "📇 Select Buyer or Mill from Google Sheet (Due / Overdue Listed First)",
        crm_opts_m,
        key="msg_crm_picker"
    )

    selected_contact_rec = crm_map_m.get(selected_crm_m)

    # Auto-sync channel, persona & commodity when switching contacts in the picker
    if selected_crm_m != st.session_state.get("last_msg_crm_picker"):
        st.session_state.last_msg_crm_picker = selected_crm_m
        if selected_contact_rec:
            rec_notes = str(selected_contact_rec.get("Notes", "")).strip()
            rec_stage = str(selected_contact_rec.get("Status", "")).strip()
            src_tab = selected_contact_rec.get("_source_tab", "Sheet1")
            if rec_notes:
                st.session_state["msg_comm"] = rec_notes
            if src_tab == "Sellers":
                c_country = selected_contact_rec.get("Country", "").lower()
                if "india" in c_country:
                    st.session_state["buyer_pers"] = "Indian Rice / Sugar Mill Export Desk"
                else:
                    st.session_state["buyer_pers"] = "Brazilian Sugar Mill / Export Desk"
            if rec_stage and rec_stage != "Prospecting":
                st.session_state["out_chan"] = "Follow-up Message"

    if selected_contact_rec:
        c_name_disp = selected_contact_rec.get("Name") or "Export / Procurement Desk"
        c_comp_disp = selected_contact_rec.get("Company") or "Company"
        c_role_disp = selected_contact_rec.get("Role") or "Decision Maker"
        c_cat_disp = selected_contact_rec.get("Category") or "Contact"
        c_stage_disp = selected_contact_rec.get("Status") or "Prospecting"
        c_fu_disp = selected_contact_rec.get("Next Follow-Up") or "Not Set"
        c_notes_disp = selected_contact_rec.get("Notes") or "No prior notes"
        extra_seller_bits = ""
        if selected_contact_rec.get("_source_tab") == "Sellers":
            reg_s = selected_contact_rec.get("RegID") or "Pending"
            ver_s = selected_contact_rec.get("Verification") or "Unverified"
            extra_seller_bits = f" | **CNPJ/IEC:** `{reg_s}` | **Verification:** `{ver_s}`"

        st.info(
            f"**CRM Context Loaded ({selected_contact_rec.get('_source_tab')}):** **{c_name_disp}** ({c_role_disp} at **{c_comp_disp}**) | "
            f"**Category:** {c_cat_disp} | **Stage:** `{c_stage_disp}` | **Follow-Up Due:** `{c_fu_disp}`{extra_seller_bits}\n\n"
            f"**Details & History:** {c_notes_disp}"
        )

    if "msg_comm" not in st.session_state:
        st.session_state["msg_comm"] = "ICUMSA 45 Sugar / Basmati Rice"
    if "out_chan" not in st.session_state:
        st.session_state["out_chan"] = "LinkedIn Connection Request / InMail"
    if "buyer_pers" not in st.session_state:
        st.session_state["buyer_pers"] = "Global Food Importer"

    m_col1, m_col2 = st.columns(2)
    with m_col1:
        buyer_persona = st.selectbox(
            "Target Counterparty Persona",
            [
                "Global Food Importer",
                "Supermarket Chain Sourcing Director",
                "Wholesale Grain/Sugar Distributor",
                "Food Processing Plant Manager",
                "Brazilian Sugar Mill / Export Desk",
                "Indian Rice / Sugar Mill Export Desk"
            ],
            key="buyer_pers"
        )
        target_commodity_msg = st.text_input("Commodity & Deal Context", key="msg_comm")
    with m_col2:
        outreach_channel = st.selectbox(
            "Outreach Channel",
            ["Follow-up Message", "LinkedIn Connection Request / InMail", "Cold Email Proposal"],
            key="out_chan"
        )
        tone = st.selectbox("Tone", ["Professional & Formal", "Direct & Commercial", "Consultative & Value-Driven"], key="out_tone")

    extra_msg_goal = st.text_input(
        "Specific Call-to-Action or Next Step (Optional)",
        placeholder="e.g., Request latest FOB Santos / Mundra indicative pricing & export specification sheet, or confirm NCNDA receipt",
        key="msg_extra_goal"
    )

    if st.button("Generate Outreach / Follow-Up Message", type="primary", key="btn_outreach"):
        with st.spinner("Drafting high-conversion trade message..."):
            try:
                if selected_contact_rec:
                    is_seller = (selected_contact_rec.get("_source_tab") == "Sellers")
                    direction_hint = (
                        "We are reaching out as Konnectatrade (Dublin, Ireland) to establish direct supply / allocation terms with this verified mill/exporter for our international LC-backed buyers."
                        if is_seller else
                        "We are reaching out as Konnectatrade (Dublin, Ireland) offering direct mill-sourced supply under secure bank-to-bank terms."
                    )
                    crm_context_block = f"""
- Counterparty Direction: {direction_hint}
- Recipient Name: {selected_contact_rec.get('Name') or 'Export / Procurement Team'}
- Recipient Company: {selected_contact_rec.get('Company') or 'N/A'}
- Recipient Job Title: {selected_contact_rec.get('Role') or buyer_persona}
- Counterparty Type / Origin: {selected_contact_rec.get('Category') or 'Counterparty'}
- Current Pipeline Stage: {selected_contact_rec.get('Status') or 'Prospecting'}
- Prior Interaction Notes, Port & Commodity Specs: {selected_contact_rec.get('Notes') or target_commodity_msg}
"""
                else:
                    crm_context_block = f"""
- Target Persona: {buyer_persona}
- Commodity & Context: {target_commodity_msg}
"""

                msg_prompt = f"""
                Draft a professional B2B commodity trading message from Jose Francis at Konnectatrade (Dublin, Ireland | www.konnectatrade.com).
{crm_context_block}- Channel: {outreach_channel}
- Tone: {tone}
- Specific Goal / Next Step: {extra_msg_goal if extra_msg_goal.strip() else 'Advance the relationship to the next concrete trade step (indicative FOB/CIF offer, spec sheet, NCNDA, or LOI/ICPO) under secure bank-to-bank terms (DLC MT700 / L/C at sight).'}

                Requirements:
                - Address the recipient naturally by name and company if provided above.
                - Reference their commodity specs, loading port, or prior notes smoothly so it reads like a genuine, well-informed message rather than a generic template.
                - Keep it crisp, authoritative, and structured with a clear, low-friction call to action.
                """
                response = call_ai_with_failover(msg_prompt)
                st.success("Outreach message generated!")
                st.markdown("---")
                st.markdown(response.text)

                if selected_contact_rec:
                    st.caption("💡 Tip: Once sent, open **Tab 4 (Buyers & Sellers CRM)** to log a timestamped note and push their **Next Follow-Up** date forward.")
            except Exception as e:
                st.error(f"Failed to generate message: {e}")

# --- TAB 3: 3-IN-1 TRADE DOCUMENT GENERATOR (FCO / SCO / LOI / ICPO) ---
with tab3:
    st.header("3-in-1 Trade Document Generator (FCO / SCO / LOI / ICPO)")
    st.write("Generate branded **Full/Soft Corporate Offers (FCO/SCO)**, **Buyer Letters of Intent (LOI)**, and bank-ready **Irrevocable Corporate Purchase Orders (ICPO)**.")

    doc_mode = st.selectbox(
        "Select Trade Document Type",
        [
            "Full Corporate Offer (FCO)",
            "Soft Corporate Offer (SCO)",
            "Buyer Letter of Intent (LOI)",
            "Irrevocable Corporate Purchase Order (ICPO)"
        ],
        key="td_doc_mode"
    )

    crm_opts_q, crm_map_q = get_combined_crm_dropdown_options(st.session_state.crm_df, st.session_state.sellers_df)
    selected_crm_q = st.selectbox(
        "📇 Auto-Fill Counterparty from Google Sheet (Buyers or Sellers)",
        crm_opts_q,
        key="q_crm_picker"
    )
    if selected_crm_q != st.session_state.get("last_q_crm_picker"):
        st.session_state.last_q_crm_picker = selected_crm_q
        if selected_crm_q in crm_map_q:
            rec = crm_map_q[selected_crm_q]
            if rec.get("_source_tab") == "Sellers":
                st.session_state["q_seller_to"] = f"{rec.get('Company')} ({rec.get('Country') or 'Origin Mill'}) via Konnectatrade"
                if rec.get("Loading Port"):
                    st.session_state["q_origin"] = rec.get("Loading Port")
                if rec.get("Commodities"):
                    st.session_state["q_spec"] = rec.get("Commodities")
            else:
                st.session_state["q_client"] = rec.get("Company") or rec.get("Name") or "Global Procurement Corp"
                st.session_state["q_rep"] = rec.get("Name") or "Procurement Director"
                if rec.get("Role", "").strip():
                    st.session_state["q_rep_title"] = rec.get("Role").strip()
                notes_val = rec.get("Notes", "").strip()
                if notes_val:
                    st.session_state["q_spec"] = notes_val

    prefix_map = {
        "Full Corporate Offer (FCO)": "KT-FCO",
        "Soft Corporate Offer (SCO)": "KT-SCO",
        "Buyer Letter of Intent (LOI)": "KT-LOI",
        "Irrevocable Corporate Purchase Order (ICPO)": "KT-ICPO"
    }
    default_ref = f"{prefix_map[doc_mode]}-{datetime.date.today().strftime('%Y%m%d')}-01"
    today_str = datetime.date.today().strftime("%B %d, %Y")

    if "q_client" not in st.session_state:
        st.session_state["q_client"] = "Global Procurement Corp"
    if "q_rep" not in st.session_state:
        st.session_state["q_rep"] = "Procurement Director"
    if "q_rep_title" not in st.session_state:
        st.session_state["q_rep_title"] = "Managing Director"
    if "q_spec" not in st.session_state:
        st.session_state["q_spec"] = "Refined White Sugar ICUMSA 45"
    if "q_origin" not in st.session_state:
        st.session_state["q_origin"] = "Santos Port, Brazil"
    if "q_seller_to" not in st.session_state:
        st.session_state["q_seller_to"] = "Verified Brazilian Sugar Mill / Exporter via Konnectatrade"

    q_col1, q_col2 = st.columns(2)
    with q_col1:
        st.subheader("1. Counterparty & Reference Details")
        quote_ref = st.text_input("Document Reference No.", value=default_ref, key="q_ref")
        client_name = st.text_input("Buyer Company Name *", key="q_client")
        buyer_reg = st.text_input("Buyer Company Reg. No.", value="", placeholder="e.g., KvK / Companies House", key="q_reg")
        client_address = st.text_input("Buyer Registered Address / Country", value="Rotterdam, Netherlands", key="q_addr")
        buyer_rep = st.text_input("Buyer Signatory Name", key="q_rep")
        buyer_title = st.text_input("Buyer Signatory Title", key="q_rep_title")
        buyer_passport = st.text_input("Buyer Signatory Passport / ID Ref (For ICPO KYC)", value="", key="q_pass")
        seller_recipient = st.text_input("Addressed Seller / Mill Desk (For LOI / ICPO)", key="q_seller_to")

    with q_col2:
        st.subheader("2. Commodity, Volume & Commercial Terms")
        quotation_commodity = st.text_input("Commodity & Specification", key="q_spec")
        origin_port = st.text_input("Origin / Loading Port", key="q_origin")
        packing = st.text_input("Packaging Specification", value="50kg PP Woven Bags with PE Liner", key="q_pack")
        v_col1, v_col2, v_col3 = st.columns(3)
        with v_col1:
            monthly_mt = st.number_input("Monthly Qty (MT)", min_value=100.0, value=12500.0, step=500.0, key="q_m_qty")
        with v_col2:
            contract_months = st.number_input("Months (1=Spot)", min_value=1, max_value=60, value=12, step=1, key="q_months")
        with v_col3:
            tolerance_pct = st.number_input("Tolerance (+/- %)", min_value=0, max_value=10, value=5, step=1, key="q_tol")

        unit_price = st.number_input("Unit Price (USD / MT)", min_value=1.0, value=485.00, step=5.0, key="q_price")
        incoterm_q = st.selectbox("Incoterm 2020", ["CIF", "FOB", "CFR"], key="q_inc")
        destination_port = st.text_input("Destination / Loading Port Name", value="Rotterdam Port, Netherlands", key="q_dest_port")
        payment_term = st.selectbox(
            "Payment Instrument",
            [
                "Irrevocable, Confirmed, Non-Transferable DLC MT700 at Sight (Top 25 World Bank)",
                "Irrevocable, Revolving L/C at Sight (100%)",
                "100% MT103 TT against Copy of B/L & SGS",
                "SBLC MT760 + MT103 Settlement"
            ],
            key="q_pay"
        )
        perf_bond = st.selectbox("Performance Bond (PB)", ["2% Operative Performance Bond by Seller", "Not Applicable (Spot TT)", "1% Performance Bond"], key="q_pb")
        validity_days = st.number_input("Document Validity (Banking Days)", min_value=1, max_value=30, value=5, key="q_val")

    # ICPO Banking Coordinates & Soft Probe Section
    bank_name = "Prime World Bank (To Be Specified)"
    bank_address = "Financial District"
    bank_swift = "XXXXXXXX"
    bank_account = "IBAN / Account Number"
    bank_officer = "Senior Trade Finance Officer"
    allow_soft_probe = True

    if doc_mode == "Irrevocable Corporate Purchase Order (ICPO)":
        st.markdown("---")
        st.subheader("3. Buyer Issuing Bank Coordinates & Soft Probe (ICPO)")
        b_col1, b_col2 = st.columns(2)
        with b_col1:
            bank_name = st.text_input("Issuing Bank Name", value="", placeholder="e.g., ING Bank N.V.", key="icpo_b_name")
            bank_address = st.text_input("Bank Branch Address", value="", placeholder="Amsterdam, Netherlands", key="icpo_b_addr")
            bank_swift = st.text_input("Bank SWIFT / BIC Code", value="", placeholder="e.g., INGBNL2A", key="icpo_b_swift")
        with b_col2:
            bank_account = st.text_input("Buyer IBAN / Account Number", value="", placeholder="NL00 INGB 0000 0000 00", key="icpo_b_acct")
            bank_officer = st.text_input("Bank Officer Name & Direct Tel/Email", value="", placeholder="Trade Finance Desk", key="icpo_b_off")
            allow_soft_probe = st.checkbox("Include Bank-to-Bank Soft Probe Authorization Clause", value=True, key="icpo_probe")

    st.markdown("---")
    default_procedures = (
        "1. Buyer issues official ICPO together with Company Registration Certificate and Signatory Passport Copy (CIS/KYC).\n"
        "2. Seller issues Draft Sales & Purchase Agreement (SPA) open for mutual amendments within 3 banking days.\n"
        "3. Buyer signs and returns SPA along with Bank Comfort Letter (BCL) / RWA capability confirmation.\n"
        "4. Seller issues Proof of Product (POP) and 2% Performance Bond (PB) via bank-to-bank SWIFT.\n"
        "5. Buyer's bank issues operative DLC (MT700) within 5 banking days; shipment commences per schedule."
    )
    procedures_text = st.text_area(
        "Standard Transaction Procedures (Editable)",
        value=default_procedures,
        height=125,
        key="q_proc"
    )

    total_quote_value = monthly_mt * contract_months * unit_price
    m_c1, m_c2 = st.columns(2)
    m_c1.metric(label="Total Volume (MT)", value=f"{monthly_mt * contract_months:,.0f} MT")
    m_c2.metric(label="Total Contract Value (USD)", value=f"${total_quote_value:,.2f}")

    pdf_bytes = build_trade_doc_pdf(
        doc_mode=doc_mode,
        doc_ref=quote_ref,
        issue_date=today_str,
        validity_days=validity_days,
        buyer_company=client_name,
        buyer_reg=buyer_reg,
        buyer_address=client_address,
        buyer_rep=buyer_rep,
        buyer_title=buyer_title,
        buyer_passport=buyer_passport,
        seller_recipient=seller_recipient,
        commodity=quotation_commodity,
        origin_port=origin_port,
        packing=packing,
        tolerance_pct=tolerance_pct,
        monthly_mt=monthly_mt,
        contract_months=contract_months,
        unit_price=unit_price,
        incoterm_q=incoterm_q,
        destination_port=destination_port,
        payment_term=payment_term,
        perf_bond=perf_bond,
        procedures_text=procedures_text,
        bank_name=bank_name,
        bank_address=bank_address,
        bank_swift=bank_swift,
        bank_account=bank_account,
        bank_officer=bank_officer,
        allow_soft_probe=allow_soft_probe
    )

    clean_client_slug = client_name.replace(" ", "_") if client_name.strip() else "Client"
    safe_filename = f"{prefix_map[doc_mode]}_{clean_client_slug}_{quote_ref}.pdf"

    st.download_button(
        label=f"📥 Download {doc_mode} PDF (.pdf)",
        data=pdf_bytes,
        file_name=safe_filename,
        mime="application/pdf",
        type="primary",
        key="btn_download_pdf"
    )

# --- TAB 4: DUAL-TAB LIVE GOOGLE SHEETS CRM (BUYERS + SELLERS / MILLS) ---
with tab4:
    st.header("Buyers & Verified Mills CRM — Live Google Sheets Sync")
    st.write("Manage both your **Buyers (`Sheet1`)** and **Brazilian & Indian Mills (`Sellers`)** inside one Google Spreadsheet.")

    if crm_load_error:
        st.error(f"Could not connect to Google Apps Script URL: {crm_load_error}")

    top_c1, top_c2 = st.columns([3, 1])
    with top_c1:
        if gsheets_connected and webapp_token:
            st.success(f"✅ Dual-Tab Live Sync Active: Buyers (`Sheet1`: {len(st.session_state.crm_df)}) & Mills (`Sellers`: {len(st.session_state.sellers_df)})")
        elif gsheets_connected:
            st.warning("Live Sync Active — add GSHEET_SECRET_TOKEN in Secrets to enable token verification.")
        else:
            st.warning("Add GSHEET_WEBAPP_URL and GSHEET_SECRET_TOKEN to Streamlit Secrets.")
    with top_c2:
        if st.button("🔄 Refresh Both Tabs", key="btn_refresh_gsheet"):
            st.session_state.force_reload_crm = True
            st.rerun()

    today_date = datetime.date.today()

    # Unified Today's Follow-Up Radar (Covers Both Buyers and Sellers)
    due_items = []
    upcoming_items = []

    for idx_f, row_f in st.session_state.crm_df.iterrows():
        status_f = str(row_f.get("Status", "")).strip()
        if status_f == "Contract Signed":
            continue
        f_date = parse_followup_date(row_f.get("Next Follow-Up", ""))
        if f_date is not None:
            days_diff = (today_date - f_date).days
            comp_f = str(row_f.get("Company", "")).strip()
            name_f = str(row_f.get("Name", "")).strip()
            label_f = f"{comp_f} — {name_f}" if (comp_f and name_f) else (comp_f or name_f or f"Buyer #{idx_f + 1}")
            entry = {
                "Tab": "Buyers (Sheet1)",
                "Counterparty": label_f,
                "Origin / Type": str(row_f.get("Category", "")).strip() or "Buyer",
                "Stage": status_f or "Prospecting",
                "Follow-Up Date": f_date.strftime("%Y-%m-%d"),
                "Urgency": f"🔴 Overdue {days_diff}d" if days_diff > 0 else ("🟠 Due Today" if days_diff == 0 else f"🟢 In {-days_diff}d"),
                "Notes": str(row_f.get("Notes", "")).strip()
            }
            if days_diff >= 0:
                due_items.append(entry)
            else:
                upcoming_items.append(entry)

    for idx_s, row_s in st.session_state.sellers_df.iterrows():
        status_s = str(row_s.get("Deal Stage", "")).strip()
        if status_s == "Contract Signed":
            continue
        f_date_s = parse_followup_date(row_s.get("Next Follow-Up", ""))
        if f_date_s is not None:
            days_diff_s = (today_date - f_date_s).days
            comp_s = str(row_s.get("Company", "")).strip()
            name_s = str(row_s.get("Contact Name", "")).strip()
            country_s = str(row_s.get("Country", "")).strip() or "Seller / Mill"
            label_s = f"{comp_s} — {name_s}" if (comp_s and name_s) else (comp_s or name_s or f"Seller #{idx_s + 1}")
            entry_s = {
                "Tab": "Sellers (Mills)",
                "Counterparty": label_s,
                "Origin / Type": country_s,
                "Stage": status_s or "Prospecting",
                "Follow-Up Date": f_date_s.strftime("%Y-%m-%d"),
                "Urgency": f"🔴 Overdue {days_diff_s}d" if days_diff_s > 0 else ("🟠 Due Today" if days_diff_s == 0 else f"🟢 In {-days_diff_s}d"),
                "Notes": str(row_s.get("Notes", "")).strip()
            }
            if days_diff_s >= 0:
                due_items.append(entry_s)
            else:
                upcoming_items.append(entry_s)

    st.subheader("⏰ Unified Follow-Up Radar (Buyers + Mills)")
    if due_items:
        st.warning(f"**Action Needed:** You have **{len(due_items)}** buyer(s) or mill(s) due or overdue today ({today_date.strftime('%d %b %Y')}).")
        with st.expander(f"📋 View {len(due_items)} Due / Overdue Follow-Up(s)", expanded=True):
            st.dataframe(pd.DataFrame(due_items), use_container_width=True, hide_index=True)
    else:
        st.info(f"✅ No overdue or due follow-ups for today ({today_date.strftime('%d %b %Y')}). Upcoming scheduled: **{len(upcoming_items)}**.")

    st.markdown("---")

    # Sub-tabs for Sellers / Mills Directory vs Buyers CRM
    sub_sellers, sub_buyers = st.tabs([
        f"🏭 Verified Sellers & Mills (`Sellers` Tab — {len(st.session_state.sellers_df)})",
        f"🤝 Buyers & Trade Contacts (`Sheet1` — {len(st.session_state.crm_df)})"
    ])

    # === SUB-TAB 1: SELLERS & MILLS DIRECTORY ===
    with sub_sellers:
        st.subheader("🏭 Brazilian & Indian Mills / Bulk Exporters Directory")
        st.write("Track direct mills and export houses with **CNPJ / IEC registration IDs**, **loading ports**, and **4-point verification status**.")

        seller_stages = [
            "Prospecting",
            "Outreach Sent",
            "Verification / KYC Check",
            "SCO / Indicative Offer Received",
            "NCNDA / IMFPA Signed",
            "Verified Active Supplier"
        ]
        verification_levels = [
            "Unverified (Research)",
            "Domain & Registry Checked",
            "CNPJ / IEC & APEDA Verified",
            "B/L & SGS Track Record Verified"
        ]

        # Seller Pipeline Metrics
        s_status_series = st.session_state.sellers_df["Deal Stage"].astype(str).str.strip()
        s_verif_series = st.session_state.sellers_df["Verification Status"].astype(str).str.strip()
        sm1, sm2, sm3, sm4 = st.columns(4)
        sm1.metric("Total Mills / Exporters", len(st.session_state.sellers_df))
        sm2.metric("Brazil Suppliers", int(st.session_state.sellers_df["Country"].astype(str).str.contains("Brazil", case=False, na=False).sum()))
        sm3.metric("India Suppliers", int(st.session_state.sellers_df["Country"].astype(str).str.contains("India", case=False, na=False).sum()))
        sm4.metric("Verified (CNPJ/IEC or B/L)", int(s_verif_series.isin(["CNPJ / IEC & APEDA Verified", "B/L & SGS Track Record Verified"]).sum()))

        st.markdown("---")
        s_act1, s_act2 = st.columns(2)

        # Add New Seller / Mill Form
        with s_act1:
            with st.expander("➕ Add New Mill / Exporter (Saves to `Sellers` Tab)", expanded=True):
                with st.form("add_seller_form", clear_on_submit=True):
                    sc1, sc2 = st.columns(2)
                    with sc1:
                        s_comp = st.text_input("Mill / Exporter Company Name *", placeholder="e.g., Usina Colombo S.A. / KRBL Ltd")
                        s_name = st.text_input("Export Manager / Contact Name", placeholder="e.g., Carlos Silva")
                        s_role = st.text_input("Job Title / Role", placeholder="e.g., Export Sales Manager")
                        s_country = st.selectbox("Country / Origin", ["Brazil", "India", "Thailand", "UAE", "USA", "Other"])
                        s_reg_id = st.text_input("CNPJ (Brazil) / IEC & APEDA ID (India)", placeholder="e.g., 49.654.234/0001-00 or IEC 0588012345")
                        s_sched_fu = st.checkbox("Schedule Next Follow-Up", value=True)
                    with sc2:
                        s_comm = st.text_input("Commodities & Grades *", placeholder="e.g., ICUMSA 45, ICUMSA 150, VHP Sugar")
                        s_port = st.text_input("Loading Port(s)", placeholder="e.g., Santos / Paranaguá or Mundra / Kakinada")
                        s_verif = st.selectbox("Verification Status", verification_levels)
                        s_profile = st.text_input("Corporate Email or LinkedIn URL", placeholder="export@company.com or https://linkedin.com/in/...")
                        s_stage = st.selectbox("Deal Stage", seller_stages)
                        s_fu_date = st.date_input("Next Follow-Up Date", value=today_date + datetime.timedelta(days=3))
                    s_notes = st.text_input("Verification & Commercial Notes", placeholder="e.g., UNICA member mill; min order 12,500 MT; accepts DLC MT700")

                    if st.form_submit_button("Save Mill to `Sellers` Tab", type="primary"):
                        if not s_comp.strip():
                            st.warning("Please enter the Mill / Exporter Company Name.")
                        else:
                            new_seller_rec = {
                                "Company": s_comp.strip(),
                                "Contact Name": s_name.strip(),
                                "Role": s_role.strip(),
                                "Country": s_country,
                                "CNPJ / IEC ID": s_reg_id.strip(),
                                "Commodities": s_comm.strip(),
                                "Loading Port": s_port.strip(),
                                "Verification Status": s_verif,
                                "Linked Profile / Email": s_profile.strip(),
                                "Deal Stage": s_stage,
                                "Next Follow-Up": s_fu_date.strftime("%Y-%m-%d") if s_sched_fu else "",
                                "Notes": s_notes.strip()
                            }
                            st.session_state.sellers_df = pd.concat([st.session_state.sellers_df, pd.DataFrame([new_seller_rec])], ignore_index=True)
                            if gsheets_connected and webapp_url:
                                try:
                                    if len(st.session_state.sellers_df) == 1:
                                        sync_all_rows_to_webapp(webapp_url, webapp_token, "Sellers", SELLER_COLS, st.session_state.sellers_df)
                                    else:
                                        add_row_to_webapp(webapp_url, webapp_token, "Sellers", [new_seller_rec[c] for c in SELLER_COLS])
                                    st.success(f"Saved **{s_comp}** to the `Sellers` tab in Google Sheets!")
                                    st.session_state.force_reload_crm = True
                                    st.rerun()
                                except Exception as e_s:
                                    st.error(f"Could not write to `Sellers` tab: {e_s}")
                            else:
                                st.success(f"Added **{s_comp}** locally.")

        # Quick Seller Verification & Stage Updater
        with s_act2:
            with st.expander("⚡ Quick Mill Verification, Stage & Note Updater", expanded=True):
                if len(st.session_state.sellers_df) == 0:
                    st.info("No mills in your `Sellers` tab yet. Add your first Brazilian or Indian mill on the left.")
                else:
                    s_labels = []
                    for i_s, r_s in st.session_state.sellers_df.iterrows():
                        comp_lbl = str(r_s.get("Company", "")).strip() or f"Mill #{i_s + 1}"
                        cnt_lbl = str(r_s.get("Country", "")).strip()
                        stg_lbl = str(r_s.get("Deal Stage", "")).strip() or "Prospecting"
                        s_labels.append(f"#{i_s + 1}: {comp_lbl} ({cnt_lbl} | {stg_lbl})")

                    sel_s_idx = st.selectbox(
                        "1. Select Mill / Exporter",
                        options=list(range(len(s_labels))),
                        format_func=lambda i: s_labels[i],
                        key="quick_seller_idx"
                    )
                    cur_s_stage = str(st.session_state.sellers_df.at[sel_s_idx, "Deal Stage"]).strip()
                    cur_s_verif = str(st.session_state.sellers_df.at[sel_s_idx, "Verification Status"]).strip()
                    cur_s_notes = str(st.session_state.sellers_df.at[sel_s_idx, "Notes"]).strip()
                    cur_s_fu = parse_followup_date(st.session_state.sellers_df.at[sel_s_idx, "Next Follow-Up"])

                    if cur_s_notes:
                        st.caption(f"Current Notes: {cur_s_notes}")

                    new_s_verif = st.selectbox(
                        "2. Verification Status",
                        options=verification_levels,
                        index=verification_levels.index(cur_s_verif) if cur_s_verif in verification_levels else 0,
                        key="quick_seller_verif"
                    )
                    new_s_stage = st.selectbox(
                        "3. Deal Stage",
                        options=seller_stages,
                        index=seller_stages.index(cur_s_stage) if cur_s_stage in seller_stages else 0,
                        key="quick_seller_stage"
                    )

                    sf_c1, sf_c2 = st.columns(2)
                    with sf_c1:
                        set_s_fu = st.checkbox("Set / Update Follow-Up", value=True, key="quick_s_fu_en")
                    with sf_c2:
                        def_s_fu = cur_s_fu if (cur_s_fu and cur_s_fu >= today_date) else (today_date + datetime.timedelta(days=3))
                        new_s_fu_date = st.date_input("Next Follow-Up Date", value=def_s_fu, disabled=not set_s_fu, key="quick_s_fu_dt")

                    today_short_s = today_date.strftime("%d %b %Y")
                    s_note_in = st.text_input(
                        f"4. Append Timestamped Note (auto-prefixed [{today_short_s}])",
                        placeholder="e.g., Verified CNPJ active on Receita Federal; sent LinkedIn InMail",
                        key="quick_s_note"
                    )

                    if st.button("Update Mill in `Sellers` Tab", type="primary", use_container_width=True, key="btn_quick_upd_seller"):
                        st.session_state.sellers_df.at[sel_s_idx, "Verification Status"] = new_s_verif
                        st.session_state.sellers_df.at[sel_s_idx, "Deal Stage"] = new_s_stage
                        st.session_state.sellers_df.at[sel_s_idx, "Next Follow-Up"] = new_s_fu_date.strftime("%Y-%m-%d") if set_s_fu else ""
                        if s_note_in.strip():
                            stamped_s = f"[{today_short_s}] {s_note_in.strip()}"
                            st.session_state.sellers_df.at[sel_s_idx, "Notes"] = f"{cur_s_notes} | {stamped_s}" if cur_s_notes else stamped_s

                        if gsheets_connected and webapp_url:
                            try:
                                sync_all_rows_to_webapp(webapp_url, webapp_token, "Sellers", SELLER_COLS, st.session_state.sellers_df)
                                st.success(f"Updated **{s_labels[sel_s_idx]}** in Google Sheet `Sellers` tab!")
                                st.session_state.force_reload_crm = True
                                st.rerun()
                            except Exception as e_su:
                                st.error(f"Failed to update `Sellers` tab: {e_su}")
                        else:
                            st.rerun()

        st.markdown("---")
        # Search & Filter Sellers Table
        sf1, sf2, sf3 = st.columns([2, 1, 1])
        with sf1:
            s_search = st.text_input("🔍 Search Mills / Exporters", placeholder="Search company, CNPJ/IEC, port, commodity...", key="s_search_box")
        with sf2:
            s_countries = ["All Countries"] + sorted([str(x) for x in st.session_state.sellers_df["Country"].dropna().unique() if str(x).strip()])
            s_filter_country = st.selectbox("Filter by Country", s_countries, key="s_filter_cnt")
        with sf3:
            s_verifs = ["All Verification Levels"] + sorted([str(x) for x in st.session_state.sellers_df["Verification Status"].dropna().unique() if str(x).strip()])
            s_filter_verif = st.selectbox("Filter by Verification", s_verifs, key="s_filter_ver")

        filt_sellers = st.session_state.sellers_df.copy()
        if s_search.strip():
            m_s = filt_sellers.astype(str).apply(lambda col: col.str.contains(s_search.strip(), case=False, na=False)).any(axis=1)
            filt_sellers = filt_sellers[m_s]
        if s_filter_country != "All Countries":
            filt_sellers = filt_sellers[filt_sellers["Country"].astype(str) == s_filter_country]
        if s_filter_verif != "All Verification Levels":
            filt_sellers = filt_sellers[filt_sellers["Verification Status"].astype(str) == s_filter_verif]

        is_s_filtered = bool(s_search.strip()) or (s_filter_country != "All Countries") or (s_filter_verif != "All Verification Levels")
        if is_s_filtered:
            st.dataframe(filt_sellers, use_container_width=True, hide_index=True)
        else:
            edited_sellers_df = st.data_editor(
                st.session_state.sellers_df,
                num_rows="dynamic",
                use_container_width=True,
                key="sellers_data_editor"
            )
            if st.button("💾 Sync `Sellers` Table Edits to Google Sheet", type="primary", key="btn_sync_sellers"):
                st.session_state.sellers_df = edited_sellers_df
                if gsheets_connected and webapp_url:
                    try:
                        sync_all_rows_to_webapp(webapp_url, webapp_token, "Sellers", SELLER_COLS, edited_sellers_df)
                        st.success("All edits synced to the `Sellers` tab in Google Sheets!")
                        st.session_state.force_reload_crm = True
                    except Exception as sync_s_err:
                        st.error(f"Failed to sync `Sellers` tab: {sync_s_err}")

        today_stamp_s = datetime.date.today().strftime("%Y%m%d")
        st.download_button(
            label="📥 Download Sellers & Mills Backup Excel (.xlsx)",
            data=convert_df_to_excel(st.session_state.sellers_df, sheet_title="Verified_Sellers_Mills"),
            file_name=f"Konnectatrade_Sellers_Database_{today_stamp_s}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="btn_dl_sellers_xlsx"
        )

    # === SUB-TAB 2: BUYERS CRM (Sheet1) ===
    with sub_buyers:
        st.subheader("📈 Buyer Deal Pipeline Summary (`Sheet1`)")
        pipeline_stages = [
            "Prospecting",
            "KYC / NCNDA Sent",
            "FCO / Quote Issued",
            "Active Negotiation",
            "Contract Signed",
            "Verified Supplier"
        ]
        status_series = st.session_state.crm_df["Status"].astype(str).str.strip()
        stage_counts = {stage: int((status_series == stage).sum()) for stage in pipeline_stages}

        extra_statuses = [s for s in status_series.unique() if s and s not in pipeline_stages]
        for extra_s in extra_statuses:
            stage_counts[extra_s] = int((status_series == extra_s).sum())

        p_cols = st.columns(len(pipeline_stages))
        for idx_s, stage_name in enumerate(pipeline_stages):
            p_cols[idx_s].metric(label=stage_name, value=stage_counts[stage_name])

        pipeline_chart_df = pd.DataFrame({
            "Deal Stage": list(stage_counts.keys()),
            "Contacts": list(stage_counts.values())
        }).set_index("Deal Stage")
        st.bar_chart(pipeline_chart_df, height=210, use_container_width=True)

        st.markdown("---")
        act_col1, act_col2 = st.columns(2)

        with act_col1:
            with st.expander("➕ Add New Buyer Contact (Saves to `Sheet1`)", expanded=False):
                with st.form("add_contact_form", clear_on_submit=True):
                    f_col1, f_col2 = st.columns(2)
                    with f_col1:
                        new_name = st.text_input("Contact Name *")
                        new_company = st.text_input("Company Name *")
                        new_role = st.text_input("Job Title / Role", placeholder="e.g., Procurement Manager")
                        schedule_new_fu = st.checkbox("Schedule Next Follow-Up Date", value=True)
                    with f_col2:
                        new_category = st.selectbox("Category", ["Buyer", "Mandate / Broker", "Logistics / Freight", "Supplier / Mill"])
                        new_linkedin = st.text_input("LinkedIn Profile URL or Email", placeholder="https://linkedin.com/in/...")
                        new_status = st.selectbox("Deal Status", pipeline_stages)
                        new_followup_date = st.date_input("Next Follow-Up Date", value=today_date + datetime.timedelta(days=3))
                    new_notes = st.text_input("Notes & Commodity Interest", placeholder="e.g., Interested in 12,500 MT ICUMSA 45 Sugar CIF Rotterdam")

                    submitted = st.form_submit_button("Save Buyer to `Sheet1`", type="primary")
                    if submitted:
                        if new_company.strip() == "" and new_name.strip() == "":
                            st.warning("Please enter at least a Contact Name or Company Name.")
                        else:
                            fu_str = new_followup_date.strftime("%Y-%m-%d") if schedule_new_fu else ""
                            new_record = {
                                "Name": new_name.strip(),
                                "Company": new_company.strip(),
                                "Role": new_role.strip(),
                                "Category": new_category,
                                "Linked Profile": new_linkedin.strip(),
                                "Status": new_status,
                                "Next Follow-Up": fu_str,
                                "Notes": new_notes.strip()
                            }
                            st.session_state.crm_df = pd.concat([st.session_state.crm_df, pd.DataFrame([new_record])], ignore_index=True)

                            if gsheets_connected and webapp_url:
                                try:
                                    if len(st.session_state.crm_df) == 1:
                                        sync_all_rows_to_webapp(webapp_url, webapp_token, "Sheet1", BUYER_COLS, st.session_state.crm_df)
                                    else:
                                        add_row_to_webapp(webapp_url, webapp_token, "Sheet1", [new_record[c] for c in BUYER_COLS])
                                    st.success(f"Saved **{new_name or new_company}** to `Sheet1`!")
                                    st.session_state.force_reload_crm = True
                                    st.rerun()
                                except Exception as save_err:
                                    st.error(f"Could not write to Google Sheet: {save_err}")

        with act_col2:
            with st.expander("⚡ Quick Buyer Status, Follow-Up & Note Updater", expanded=True):
                if len(st.session_state.crm_df) == 0:
                    st.info("No buyers in `Sheet1` yet.")
                else:
                    contact_labels = []
                    for idx_c, r_c in st.session_state.crm_df.iterrows():
                        c_comp = str(r_c.get("Company", "")).strip()
                        c_name = str(r_c.get("Name", "")).strip()
                        c_stat = str(r_c.get("Status", "")).strip() or "Prospecting"
                        title_part = f"{c_comp} — {c_name}" if (c_comp and c_name) else (c_comp or c_name or f"Row #{idx_c + 1}")
                        contact_labels.append(f"#{idx_c + 1}: {title_part} ({c_stat})")

                    selected_idx = st.selectbox(
                        "1. Select Buyer Contact",
                        options=list(range(len(contact_labels))),
                        format_func=lambda i: contact_labels[i],
                        key="quick_status_contact_idx"
                    )
                    current_status_val = str(st.session_state.crm_df.at[selected_idx, "Status"]).strip()
                    current_notes_val = str(st.session_state.crm_df.at[selected_idx, "Notes"]).strip()
                    current_fu_parsed = parse_followup_date(st.session_state.crm_df.at[selected_idx, "Next Follow-Up"])
                    default_stage_idx = pipeline_stages.index(current_status_val) if current_status_val in pipeline_stages else 0

                    if current_notes_val:
                        st.caption(f"Current Notes: {current_notes_val}")

                    target_new_status = st.selectbox(
                        "2. Move to New Deal Stage",
                        options=pipeline_stages,
                        index=default_stage_idx,
                        key="quick_status_target_stage"
                    )

                    fu_u_col1, fu_u_col2 = st.columns([1, 1])
                    with fu_u_col1:
                        keep_or_set_fu = st.checkbox("Set / Update Follow-Up Date", value=True, key="quick_fu_enabled")
                    with fu_u_col2:
                        default_fu_val = current_fu_parsed if (current_fu_parsed and current_fu_parsed >= today_date) else (today_date + datetime.timedelta(days=3))
                        target_fu_date = st.date_input("Next Follow-Up Date", value=default_fu_val, disabled=not keep_or_set_fu, key="quick_fu_date_picker")

                    today_short = today_date.strftime("%d %b %Y")
                    quick_note_input = st.text_input(
                        f"3. Append Timestamped Note (auto-prefixed [{today_short}])",
                        placeholder="e.g., Sent NCNDA or Issued FCO for 12,500 MT",
                        key="quick_status_note_input"
                    )

                    if st.button("Update Buyer in `Sheet1`", type="primary", use_container_width=True, key="btn_quick_update_status"):
                        st.session_state.crm_df.at[selected_idx, "Status"] = target_new_status
                        st.session_state.crm_df.at[selected_idx, "Next Follow-Up"] = target_fu_date.strftime("%Y-%m-%d") if keep_or_set_fu else ""
                        clean_new_note = quick_note_input.strip()
                        if clean_new_note:
                            stamped_entry = f"[{today_short}] {clean_new_note}"
                            st.session_state.crm_df.at[selected_idx, "Notes"] = f"{current_notes_val} | {stamped_entry}" if current_notes_val else stamped_entry

                        updated_label = contact_labels[selected_idx].split(" (")[0]
                        if gsheets_connected and webapp_url:
                            try:
                                sync_all_rows_to_webapp(webapp_url, webapp_token, "Sheet1", BUYER_COLS, st.session_state.crm_df)
                                st.success(f"Updated **{updated_label}** → **{target_new_status}** in `Sheet1`!")
                                st.session_state.force_reload_crm = True
                                st.rerun()
                            except Exception as upd_err:
                                st.error(f"Failed to update `Sheet1`: {upd_err}")
                        else:
                            st.rerun()

        st.markdown("---")
        s_col1, s_col2, s_col3 = st.columns([2, 1, 1])
        with s_col1:
            search_term = st.text_input("🔍 Search Buyers", placeholder="Search name, company, commodity in notes...", key="crm_search")
        with s_col2:
            categories_list = ["All Categories"] + sorted([str(x) for x in st.session_state.crm_df["Category"].dropna().unique() if str(x).strip()])
            filter_category = st.selectbox("Filter by Category", categories_list, key="crm_filter_cat")
        with s_col3:
            statuses_list = ["All Statuses"] + sorted([str(x) for x in st.session_state.crm_df["Status"].dropna().unique() if str(x).strip()])
            filter_status = st.selectbox("Filter by Status", statuses_list, key="crm_filter_status")

        filtered_df = st.session_state.crm_df.copy()
        if search_term.strip():
            mask = filtered_df.astype(str).apply(lambda col: col.str.contains(search_term.strip(), case=False, na=False)).any(axis=1)
            filtered_df = filtered_df[mask]
        if filter_category != "All Categories":
            filtered_df = filtered_df[filtered_df["Category"].astype(str) == filter_category]
        if filter_status != "All Statuses":
            filtered_df = filtered_df[filtered_df["Status"].astype(str) == filter_status]

        is_filtered = bool(search_term.strip()) or (filter_category != "All Categories") or (filter_status != "All Statuses")
        if is_filtered:
            st.dataframe(filtered_df, use_container_width=True, hide_index=True)
        else:
            edited_df = st.data_editor(
                st.session_state.crm_df,
                num_rows="dynamic",
                use_container_width=True,
                key="crm_data_editor"
            )
            if st.button("💾 Sync Buyer Table Edits to `Sheet1`", type="primary", key="btn_sync_table"):
                st.session_state.crm_df = edited_df
                if gsheets_connected and webapp_url:
                    try:
                        sync_all_rows_to_webapp(webapp_url, webapp_token, "Sheet1", BUYER_COLS, edited_df)
                        st.success("All buyer edits synced to `Sheet1`!")
                        st.session_state.force_reload_crm = True
                    except Exception as sync_err:
                        st.error(f"Failed to sync edits: {sync_err}")

        today_stamp = datetime.date.today().strftime("%Y%m%d")
        st.download_button(
            label="📥 Download Buyers Backup Excel (.xlsx)",
            data=convert_df_to_excel(st.session_state.crm_df, sheet_title="LinkedIn_Buyer_Database"),
            file_name=f"LinkedIn_Buyer_Database_{today_stamp}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="btn_dl_crm_xlsx"
        )

# --- TAB 5: BROKERAGE COMMISSION, MARGIN & INCOTERMS CALCULATOR ---
with tab5:
    st.header("Brokerage Commission, Margin & Incoterms Calculator")
    st.write("Structure your supplier-to-buyer markup, calculate monthly and annual commission payouts, and model sub-broker splits.")

    c_col1, c_col2 = st.columns(2)

    with c_col1:
        st.subheader("1. Deal Pricing & Commission Markup")
        deal_commodity = st.text_input("Deal Commodity & Terms", value="ICUMSA 45 Sugar — CIF Destination", key="comm_deal_name")
        counterparty_note = st.text_input("Counterparty / Deal Reference (For PDF Sheet)", value="", placeholder="e.g., Rotterdam Sugar Importer — KT-2026-01", key="comm_cp_note")
        supplier_net_price = st.number_input("Supplier Net Price ($ / MT)", min_value=1.0, value=475.00, step=1.0, key="comm_sup_price")
        commission_per_mt = st.number_input("Total Brokerage Commission / Markup ($ / MT)", min_value=0.5, value=10.00, step=0.5, key="comm_per_mt")
        buyer_gross_price = supplier_net_price + commission_per_mt
        st.info(f"**Buyer Gross Quote Price:** **${buyer_gross_price:,.2f} / MT**")

    with c_col2:
        st.subheader("2. Shipment Volume & Mandate Split")
        monthly_volume_mt = st.number_input("Shipment Volume per Month (MT)", min_value=100.0, value=12500.0, step=500.0, key="comm_vol_mt")
        contract_months = st.number_input("Contract Duration (Months — 1 for Spot)", min_value=1, max_value=60, value=12, step=1, key="comm_months")
        konnecta_share_pct = st.slider("Konnectatrade Commission Share (%)", min_value=1, max_value=100, value=100, step=1, key="comm_share_pct")

    total_contract_mt = monthly_volume_mt * contract_months
    monthly_gross_value = monthly_volume_mt * buyer_gross_price
    total_gross_value = total_contract_mt * buyer_gross_price

    monthly_total_comm = monthly_volume_mt * commission_per_mt
    total_contract_comm = total_contract_mt * commission_per_mt

    konnecta_monthly_net = monthly_total_comm * (konnecta_share_pct / 100.0)
    konnecta_total_net = total_contract_comm * (konnecta_share_pct / 100.0)
    partner_total_payout = total_contract_comm - konnecta_total_net

    st.markdown("---")
    st.subheader("3. Payout & Deal Summary")

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Total Contract Volume", f"{total_contract_mt:,.0f} MT")
    k2.metric("Gross Contract Value", f"${total_gross_value:,.2f}")
    k3.metric("Konnectatrade Monthly Net", f"${konnecta_monthly_net:,.2f}")
    k4.metric("Konnectatrade Total Net", f"${konnecta_total_net:,.2f}")

    summary_rows = [
        {"Metric": "Commodity & Delivery Terms", "Value": deal_commodity},
        {"Metric": "Supplier Net Price", "Value": f"USD ${supplier_net_price:,.2f} / MT"},
        {"Metric": "Total Brokerage Commission", "Value": f"USD ${commission_per_mt:,.2f} / MT"},
        {"Metric": "Buyer Gross Quote Price", "Value": f"USD ${buyer_gross_price:,.2f} / MT"},
        {"Metric": "Monthly Volume × Duration", "Value": f"{monthly_volume_mt:,.0f} MT × {contract_months} month(s) = {total_contract_mt:,.0f} MT"},
        {"Metric": "Monthly Gross Invoice Value", "Value": f"USD ${monthly_gross_value:,.2f}"},
        {"Metric": "Total Gross Contract Value", "Value": f"USD ${total_gross_value:,.2f}"},
        {"Metric": f"Konnectatrade Net Share ({konnecta_share_pct}%)", "Value": f"USD ${konnecta_total_net:,.2f} (${konnecta_monthly_net:,.2f} / mo)"},
        {"Metric": f"Co-Broker / Mandate Share ({100 - konnecta_share_pct}%)", "Value": f"USD ${partner_total_payout:,.2f}"},
    ]
    summary_df = pd.DataFrame(summary_rows)
    st.dataframe(summary_df, use_container_width=True, hide_index=True)

    st.markdown("---")
    st.subheader("4. Incoterms FOB → CIF Cost Buildup")
    i_col1, i_col2, i_col3, i_col4 = st.columns(4)
    with i_col1:
        base_fob = st.number_input("Base FOB Price ($/MT)", value=450.0, key="inc_fob")
    with i_col2:
        freight_cost = st.number_input("Ocean Freight ($/MT)", value=45.0, key="inc_freight")
    with i_col3:
        insurance_cost = st.number_input("Marine Insurance ($/MT)", value=3.5, key="inc_ins")
    with i_col4:
        total_cif = base_fob + freight_cost + insurance_cost
        st.metric("Calculated CIF Price", f"${total_cif:,.2f} / MT")

    st.markdown("---")
    comm_date_compact = datetime.date.today().strftime("%Y%m%d")
    comm_sheet_ref = f"KT-COMM-{comm_date_compact}-01"
    comm_issue_date = datetime.date.today().strftime("%B %d, %Y")

    comm_pdf_bytes = build_commission_breakdown_pdf(
        sheet_ref=comm_sheet_ref,
        issue_date=comm_issue_date,
        deal_commodity=deal_commodity,
        counterparty_note=counterparty_note,
        supplier_net_price=supplier_net_price,
        commission_per_mt=commission_per_mt,
        buyer_gross_price=buyer_gross_price,
        monthly_volume_mt=monthly_volume_mt,
        contract_months=contract_months,
        total_contract_mt=total_contract_mt,
        monthly_gross_value=monthly_gross_value,
        total_gross_value=total_gross_value,
        monthly_total_comm=monthly_total_comm,
        total_contract_comm=total_contract_comm,
        konnecta_share_pct=konnecta_share_pct,
        konnecta_monthly_net=konnecta_monthly_net,
        konnecta_total_net=konnecta_total_net,
        partner_total_payout=partner_total_payout,
        base_fob=base_fob,
        freight_cost=freight_cost,
        insurance_cost=insurance_cost,
        total_cif=total_cif
    )

    dl_c1, dl_c2 = st.columns(2)
    with dl_c1:
        st.download_button(
            label="📥 Download Commission Breakdown PDF (.pdf)",
            data=comm_pdf_bytes,
            file_name=f"Konnectatrade_Commission_Breakdown_{comm_date_compact}.pdf",
            mime="application/pdf",
            type="primary",
            key="btn_dl_comm_pdf"
        )
    with dl_c2:
        st.download_button(
            label="📥 Download Deal Commission Sheet (.csv)",
            data=summary_df.to_csv(index=False).encode("utf-8"),
            file_name=f"Konnectatrade_Commission_Sheet_{comm_date_compact}.csv",
            mime="text/csv",
            key="btn_dl_comm_csv"
        )

# --- TAB 6: NCNDA / IMFPA PDF AGREEMENT GENERATOR ---
with tab6:
    st.header("NCNDA & IMFPA Legal Agreement PDF Generator")
    st.write("Generate ICC Pub. No. 769 aligned agreements with auto-calculated Seller/Buyer Paymaster group splits, Notary Public jurat, and Bank Endorsement blocks.")

    crm_opts_a, crm_map_a = get_combined_crm_dropdown_options(st.session_state.crm_df, st.session_state.sellers_df)
    selected_crm_a = st.selectbox(
        "📇 Auto-Fill Counterparty from Google Sheet (Buyers or Sellers)",
        crm_opts_a,
        key="agr_crm_picker"
    )
    if selected_crm_a != st.session_state.get("last_agr_crm_picker"):
        st.session_state.last_agr_crm_picker = selected_crm_a
        if selected_crm_a in crm_map_a:
            rec = crm_map_a[selected_crm_a]
            st.session_state["agr_comp_b"] = rec.get("Company") or rec.get("Name") or "Global Commodities Trading Ltd"
            st.session_state["agr_rep_b"] = rec.get("Name") or "Managing Director"
            if rec.get("Role", "").strip():
                st.session_state["agr_role_b"] = rec.get("Role").strip()
            if rec.get("RegID", "").strip():
                st.session_state["agr_reg_b"] = rec.get("RegID").strip()
            if rec.get("Country", "").strip():
                st.session_state["agr_country_b"] = rec.get("Country").strip()
            if rec.get("Loading Port", "").strip():
                st.session_state["agr_origin"] = rec.get("Loading Port").strip()
            if rec.get("_source_tab") == "Sellers":
                st.session_state["agr_payor_role"] = "Payor / Seller (Mill / Exporter)"
            profile_val = rec.get("Linked Profile", "").strip()
            if "@" in profile_val:
                st.session_state["agr_email_b"] = profile_val
            if rec.get("Commodities", "").strip():
                st.session_state["agr_comm"] = rec.get("Commodities").strip()

    if "agr_comp_b" not in st.session_state:
        st.session_state["agr_comp_b"] = "Global Commodities Trading Ltd"
    if "agr_rep_b" not in st.session_state:
        st.session_state["agr_rep_b"] = "Managing Director"
    if "agr_role_b" not in st.session_state:
        st.session_state["agr_role_b"] = "Director / Authorized Mandate"
    if "agr_email_b" not in st.session_state:
        st.session_state["agr_email_b"] = "contracts@counterparty.com"
    if "agr_comm" not in st.session_state:
        st.session_state["agr_comm"] = "Refined White Sugar ICUMSA 45"
    if "agr_reg_b" not in st.session_state:
        st.session_state["agr_reg_b"] = ""
    if "agr_country_b" not in st.session_state:
        st.session_state["agr_country_b"] = "Netherlands"
    if "agr_origin" not in st.session_state:
        st.session_state["agr_origin"] = "Santos Port, Brazil"
    if "agr_payor_role" not in st.session_state:
        st.session_state["agr_payor_role"] = "Payor / Buyer"

    today_compact = datetime.date.today().strftime("%Y%m%d")
    default_agr_ref = f"KT-AGR-{today_compact}-01"
    default_tx_code = f"KT-TX-{today_compact}-01"
    agr_today = datetime.date.today().strftime("%B %d, %Y")

    a_col1, a_col2 = st.columns(2)
    with a_col1:
        st.subheader("1. Party A (Konnectatrade) & Governing Terms")
        doc_type = st.selectbox(
            "Agreement Type",
            [
                "Combined NCNDA + IMFPA Master Agreement",
                "NCNDA (Non-Circumvention & Non-Disclosure Agreement)",
                "IMFPA (Irrevocable Master Fee Protection Agreement)"
            ],
            key="agr_type"
        )
        payor_role = st.selectbox(
            "Party B Role / Designated Payor",
            ["Payor / Buyer", "Payor / Seller (Mill / Exporter)", "Counterparty / Co-Broker Mandate"],
            key="agr_payor_role"
        )
        agreement_ref = st.text_input("Agreement Reference No.", value=default_agr_ref, key="agr_ref")
        transaction_code = st.text_input("Transaction Code", value=default_tx_code, key="agr_tx_code")
        spa_ref = st.text_input("Underlying SPA / Contract Ref (If Issued)", value="", placeholder="e.g., SPA-BR-2026-004", key="agr_spa_ref")
        party_a_reg = st.text_input("Konnectatrade Company Reg. No.", value="", placeholder="e.g., CRO Reg. No.", key="agr_reg_a")
        party_a_address = st.text_input("Konnectatrade Registered Address", value="Dublin, Ireland", key="agr_addr_a")
        party_a_rep = st.text_input("Konnectatrade Authorized Signatory", value="Jose Francis", key="agr_rep_a")
        party_a_id = st.text_input("Party A Signatory Passport / ID Ref (Optional)", value="", key="agr_id_a")
        governing_law = st.selectbox("Governing Law & Jurisdiction", ["Ireland (Dublin)", "England & Wales (London)", "Switzerland (Zurich)"], key="agr_law")
        validity_years = st.number_input("Non-Circumvention Protection Period (Years)", min_value=1, max_value=10, value=5, key="agr_years")

    with a_col2:
        st.subheader("2. Party B (Counterparty / Payor KYC)")
        party_b_company = st.text_input("Counterparty Company Name *", key="agr_comp_b")
        party_b_reg = st.text_input("Counterparty Company Reg. No. (CNPJ / IEC / KvK)", placeholder="e.g., KvK / Companies House / CNPJ", key="agr_reg_b")
        party_b_address = st.text_input("Counterparty Registered Address", value="", placeholder="Street, City, Postal Code, Country", key="agr_addr_b")
        party_b_rep = st.text_input("Counterparty Signatory Name *", key="agr_rep_b")
        party_b_role = st.text_input("Counterparty Signatory Title", key="agr_role_b")
        party_b_id = st.text_input("Party B Signatory Passport / ID Ref (Optional)", value="", key="agr_id_b")
        party_b_country = st.text_input("Counterparty Country / Jurisdiction", key="agr_country_b")
        party_b_email = st.text_input("Counterparty Email Address", key="agr_email_b")

    st.markdown("---")
    st.subheader("3. Commodity Schedule & Pricing")
    s_col1, s_col2, s_col3 = st.columns(3)
    with s_col1:
        agr_commodity = st.text_input("Covered Commodity", key="agr_comm")
        origin_port_agr = st.text_input("Origin / Loading Port", key="agr_origin")
        delivery_port_agr = st.text_input("Delivery Terms / Destination Port", value="CIF Rotterdam / Destination Port", key="agr_deliv")
    with s_col2:
        monthly_qty_mt = st.number_input("Monthly Shipment Quantity (MT)", min_value=100.0, value=12500.0, step=500.0, key="agr_m_qty")
        contract_months_agr = st.number_input("Contract Duration (Months — 1 for Spot)", min_value=1, max_value=60, value=12, step=1, key="agr_months")
        total_qty_mt = monthly_qty_mt * contract_months_agr
        st.info(f"**Total Contract Volume:** **{total_qty_mt:,.0f} MT**")
    with s_col3:
        net_price_mt = st.number_input("Seller Net Price ($ / MT)", min_value=1.0, value=475.0, step=1.0, key="agr_net_p")
        total_comm_mt = st.number_input("Total Protected Commission ($ / MT)", min_value=0.5, value=10.0, step=0.5, key="agr_comm_mt")
        gross_price_mt = net_price_mt + total_comm_mt
        st.info(f"**Buyer Gross Price:** **${gross_price_mt:,.2f} / MT** (Total Fee: **${total_qty_mt * total_comm_mt:,.2f}**)")

    paymaster_groups = []
    include_notary = True
    include_bank_endorsement = True

    if "IMFPA" in doc_type:
        st.markdown("---")
        st.subheader("4. Multi-Group Paymaster Commission Splits (Auto-Calculated)")
        st.write("Allocate your per-MT commission across Seller-Side and Buyer-Side Paymaster groups. Set any unused group rate to `0.00` to omit it from the PDF.")

        p_col1, p_col2 = st.columns(2)
        with p_col1:
            st.markdown("**Seller-Side Paymaster Group**")
            s1_ben = st.text_input("Seller-Side Beneficiary / Paymaster Name", value="Konnectatrade (Seller Mandate)", key="pm_s1_ben")
            s1_rate = st.number_input("Seller-Side Commission ($ / MT)", min_value=0.0, value=5.0, step=0.25, key="pm_s1_rate")
            s1_bank = st.text_input("Bank Name", value="Nominated EU / Irish Bank", key="pm_s1_bank")
            s1_swift = st.text_input("SWIFT / BIC Code", value="To Be Nominated", key="pm_s1_swift")
            s1_acct = st.text_input("IBAN / Account Number", value="To Be Nominated", key="pm_s1_acct")

            st.markdown("---")
            st.markdown("**Buyer-Side Group 1 (Buyer Mandate / Konnectatrade)**")
            b1_ben = st.text_input("Buyer Group 1 Beneficiary / Paymaster", value="Konnectatrade", key="pm_b1_ben")
            b1_rate = st.number_input("Buyer Group 1 Commission ($ / MT)", min_value=0.0, value=5.0, step=0.25, key="pm_b1_rate")
            b1_bank = st.text_input("Group 1 Bank Name", value="Nominated EU / Irish Bank", key="pm_b1_bank")
            b1_swift = st.text_input("Group 1 SWIFT / BIC", value="To Be Nominated", key="pm_b1_swift")
            b1_acct = st.text_input("Group 1 IBAN / Account", value="To Be Nominated", key="pm_b1_acct")

        with p_col2:
            st.markdown("**Buyer-Side Group 2 (Facilitator — Set $0.00 if None)**")
            b2_ben = st.text_input("Buyer Group 2 Beneficiary / Paymaster", value="Co-Broker / Facilitator", key="pm_b2_ben")
            b2_rate = st.number_input("Buyer Group 2 Commission ($ / MT)", min_value=0.0, value=0.0, step=0.25, key="pm_b2_rate")
            b2_bank = st.text_input("Group 2 Bank Name", value="Nominated Bank", key="pm_b2_bank")
            b2_swift = st.text_input("Group 2 SWIFT / BIC", value="To Be Nominated", key="pm_b2_swift")
            b2_acct = st.text_input("Group 2 IBAN / Account", value="To Be Nominated", key="pm_b2_acct")

            st.markdown("---")
            st.markdown("**Buyer-Side Group 3 (Intermediary — Set $0.00 if None)**")
            b3_ben = st.text_input("Buyer Group 3 Beneficiary / Paymaster", value="Introducer / Intermediary", key="pm_b3_ben")
            b3_rate = st.number_input("Buyer Group 3 Commission ($ / MT)", min_value=0.0, value=0.0, step=0.25, key="pm_b3_rate")
            b3_bank = st.text_input("Group 3 Bank Name", value="Nominated Bank", key="pm_b3_bank")
            b3_swift = st.text_input("Group 3 SWIFT / BIC", value="To Be Nominated", key="pm_b3_swift")
            b3_acct = st.text_input("Group 3 IBAN / Account", value="To Be Nominated", key="pm_b3_acct")

        allocated_sum = s1_rate + b1_rate + b2_rate + b3_rate
        if abs(allocated_sum - total_comm_mt) < 0.001:
            st.success(f"✅ Paymaster Split Balanced: **${allocated_sum:,.2f} / MT** allocated = **${allocated_sum * total_qty_mt:,.2f}** total across {total_qty_mt:,.0f} MT.")
        else:
            st.warning(f"⚠️ Split Check: Your groups total **${allocated_sum:,.2f} / MT**, while Total Protected Commission above is set to **${total_comm_mt:,.2f} / MT**.")

        paymaster_groups = [
            {"role_label": "Seller Side (Group 1)", "beneficiary": s1_ben, "rate_mt": s1_rate, "bank_name": s1_bank, "swift": s1_swift, "account": s1_acct},
            {"role_label": "Buyer Side (Group 1 - Mandate)", "beneficiary": b1_ben, "rate_mt": b1_rate, "bank_name": b1_bank, "swift": b1_swift, "account": b1_acct},
            {"role_label": "Buyer Side (Group 2 - Facilitator)", "beneficiary": b2_ben, "rate_mt": b2_rate, "bank_name": b2_bank, "swift": b2_swift, "account": b2_acct},
            {"role_label": "Buyer Side (Group 3 - Intermediary)", "beneficiary": b3_ben, "rate_mt": b3_rate, "bank_name": b3_bank, "swift": b3_swift, "account": b3_acct},
        ]

        e_col1, e_col2 = st.columns(2)
        with e_col1:
            include_notary = st.checkbox("Include Notary Public Acknowledgment Block", value=True, key="agr_inc_notary")
        with e_col2:
            include_bank_endorsement = st.checkbox("Include Payor Bank / Paymaster Endorsement Block", value=True, key="agr_inc_bank")

    st.markdown("---")
    agr_pdf_bytes = build_agreement_pdf(
        doc_type=doc_type,
        agreement_ref=agreement_ref,
        transaction_code=transaction_code,
        spa_ref=spa_ref,
        effective_date=agr_today,
        payor_role=payor_role,
        party_a_reg=party_a_reg,
        party_a_address=party_a_address,
        party_a_rep=party_a_rep,
        party_a_id=party_a_id,
        party_b_company=party_b_company,
        party_b_reg=party_b_reg,
        party_b_address=party_b_address,
        party_b_rep=party_b_rep,
        party_b_role=party_b_role,
        party_b_id=party_b_id,
        party_b_country=party_b_country,
        party_b_email=party_b_email,
        commodity_desc=agr_commodity,
        origin_port_agr=origin_port_agr,
        delivery_port_agr=delivery_port_agr,
        monthly_qty_mt=monthly_qty_mt,
        contract_months_agr=contract_months_agr,
        total_qty_mt=total_qty_mt,
        gross_price_mt=gross_price_mt,
        net_price_mt=net_price_mt,
        total_comm_mt=total_comm_mt,
        paymaster_groups=paymaster_groups,
        governing_law=governing_law,
        validity_years=validity_years,
        include_notary=include_notary,
        include_bank_endorsement=include_bank_endorsement
    )

    clean_party_b = party_b_company.replace(" ", "_") if party_b_company.strip() else "Counterparty"
    agr_filename = f"Konnectatrade_Agreement_{clean_party_b}_{agreement_ref}.pdf"

    st.download_button(
        label="📥 Download Upgraded ICC Pub. 769 Agreement (.pdf)",
        data=agr_pdf_bytes,
        file_name=agr_filename,
        mime="application/pdf",
        type="primary",
        key="btn_dl_agr_pdf"
    )

# --- TAB 7: API DIAGNOSTIC ---
with tab7:
    st.header("Multi-Vendor API Diagnostic Center")
    if st.button("Run Full Multi-Vendor Connection Test", key="btn_diag"):
        try:
            prompt_diag = "Say 'Konnectatrade multi-vendor failover AI engine is connected and working!'"
            response = call_ai_with_failover(prompt_diag)
            st.success(f"🤖 AI Response: {response.text}")
        except Exception as e:
            st.error(f"Connection failed across all providers: {e}")