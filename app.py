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
    st.write("Authorized Personnel Only. Please enter your operations password to access the dashboard and buyer database.")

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
def convert_df_to_excel(df):
    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="LinkedIn_Buyer_Database")
    return output.getvalue()

# Google Apps Script Bridge Functions (Token-Authenticated)
EXPECTED_COLS = ["Name", "Company", "Role", "Category", "Linked Profile", "Status", "Notes"]

def fetch_contacts_from_webapp(url, token):
    resp = requests.get(url, params={"token": token}, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    if isinstance(data, dict) and data.get("error"):
        raise Exception(f"Apps Script rejected request: {data['error']} (verify GSHEET_SECRET_TOKEN matches Code.gs)")
    if not data or len(data) < 1:
        return pd.DataFrame(columns=EXPECTED_COLS)
    headers = [str(h).strip() for h in data[0]]
    data_rows = data[1:] if len(data) > 1 else []
    df = pd.DataFrame(data_rows, columns=headers)
    for col in EXPECTED_COLS:
        if col not in df.columns:
            df[col] = "Prospecting" if col == "Status" else ""
    return df[EXPECTED_COLS].fillna("").astype(str)

def add_contact_to_webapp(url, token, row_values):
    resp = requests.post(url, json={"token": token, "action": "add", "row": row_values}, timeout=15)
    resp.raise_for_status()
    res_json = resp.json()
    if isinstance(res_json, dict) and res_json.get("error"):
        raise Exception(f"Apps Script rejected write: {res_json['error']}")

def sync_all_contacts_to_webapp(url, token, df):
    rows_matrix = [EXPECTED_COLS] + df[EXPECTED_COLS].fillna("").astype(str).values.tolist()
    resp = requests.post(url, json={"token": token, "action": "replace", "rows": rows_matrix}, timeout=15)
    resp.raise_for_status()
    res_json = resp.json()
    if isinstance(res_json, dict) and res_json.get("error"):
        raise Exception(f"Apps Script rejected sync: {res_json['error']}")

# Preload Google Sheet CRM so Tab 3, Tab 4, and Tab 6 all share live contacts
webapp_url = st.secrets.get("GSHEET_WEBAPP_URL", "").strip()
webapp_token = st.secrets.get("GSHEET_SECRET_TOKEN", "").strip()
gsheets_connected = False
crm_load_error = None

if webapp_url:
    try:
        if "crm_df" not in st.session_state or st.session_state.get("force_reload_crm", False):
            st.session_state.crm_df = fetch_contacts_from_webapp(webapp_url, webapp_token)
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
        "Notes": "Interested in ICUMSA 45 Sugar"
    }])

def get_crm_dropdown_options(df):
    options = ["— Manual Entry (Do Not Auto-Fill) —"]
    mapping = {}
    for idx, row in df.iterrows():
        comp = str(row.get("Company", "")).strip()
        name = str(row.get("Name", "")).strip()
        cat = str(row.get("Category", "")).strip()
        if not comp and not name:
            continue
        display_main = f"{comp} — {name}" if (comp and name) else (comp or name)
        label = f"{display_main} [{cat}]" if cat else display_main
        if label in mapping:
            label = f"{label} (#{idx + 1})"
        options.append(label)
        mapping[label] = row.to_dict()
    return options, mapping

# Build Branded Commercial Quotation PDF
def build_quotation_pdf(quote_ref, issue_date, client_name, client_address, commodity, origin_port, packing, quantity_mt, unit_price, incoterm_q, payment_term, validity_days):
    total_val = quantity_mt * unit_price
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 18, 18)
    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(24, 58, 55)
    pdf.rect(18, 18, 174, 24, style="F")
    pdf.set_xy(23, 22)
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(0, 8, "KONNECTATRADE", new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(23)
    pdf.set_font("Helvetica", size=9)
    pdf.set_text_color(220, 230, 228)
    pdf.cell(0, 5, "International Commodity Trade & Brokerage | Dublin, Ireland | www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(12)

    # Document Title & Reference
    pdf.set_text_color(20, 20, 20)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 8, "OFFICIAL COMMERCIAL QUOTATION (FCO / SCO)", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=10)
    pdf.set_text_color(80, 80, 80)
    pdf.cell(0, 6, clean_pdf_text(f"Reference No: {quote_ref}   |   Issue Date: {issue_date}   |   Validity: {validity_days} Banking Days"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

    # Buyer Box
    pdf.set_fill_color(245, 247, 246)
    pdf.set_draw_color(200, 210, 208)
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 7, "  ISSUED TO (BUYER):", border="LTR", fill=True, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(20, 20, 20)
    pdf.cell(0, 6, clean_pdf_text(f"  {client_name}"), border="LR", fill=True, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=10)
    pdf.set_text_color(60, 60, 60)
    pdf.cell(0, 6, clean_pdf_text(f"  {client_address if client_address else 'International Procurement Department'}"), border="LBR", fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)

    # Commercial Offer Table
    header_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(24, 58, 55))
    body_style = FontFace(color=(20, 20, 20), fill_color=(255, 255, 255))
    rows = [
        ("Commodity & Specification", clean_pdf_text(commodity)),
        ("Origin / Loading Port", clean_pdf_text(origin_port)),
        ("Packaging", clean_pdf_text(packing)),
        ("Contract Quantity", f"{quantity_mt:,.2f} Metric Tons (MT)"),
        ("Delivery Terms (Incoterm)", clean_pdf_text(incoterm_q)),
        ("Unit Price", f"USD ${unit_price:,.2f} / MT"),
        ("Total Contract Value", f"USD ${total_val:,.2f}"),
        ("Payment Instrument", clean_pdf_text(payment_term)),
        ("Inspection", "SGS / Bureau Veritas at Loading Port (Seller's Expense)"),
    ]

    pdf.set_font("Helvetica", size=10)
    with pdf.table(
        col_widths=(38, 62),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=7.5
    ) as table:
        table.row(["Commercial Parameter", "Offered Terms & Specifications"])
        for param, val in rows:
            table.row([param, val], style=body_style)

    pdf.ln(8)

    # Standard Trade Conditions
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 6, "STANDARD COMMERCIAL CONDITIONS:", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=9)
    pdf.set_text_color(60, 60, 60)
    conditions = (
        f"1. This quotation is valid for {validity_days} banking days from the date of issuance and is subject to final seller confirmation and vessel availability.\n"
        "2. All transactions are conducted strictly under ICC Incoterms 2020 and UCP 600 banking rules.\n"
        "3. Standard buyer KYC/CIS and Proof of Funds (BCL/RWA) are required prior to draft SPA issuance."
    )
    pdf.multi_cell(0, 5, clean_pdf_text(conditions))
    pdf.ln(10)

    # Sign-off
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(20, 20, 20)
    pdf.cell(0, 6, "Authorized By:", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=10)
    pdf.cell(0, 6, "Konnectatrade Operations & Trade Desk", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(90, 90, 90)
    pdf.cell(0, 5, "Dublin, Ireland  |  info@konnectatrade.com  |  www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())

# Build Branded NCNDA / IMFPA Legal Agreement PDF
def build_agreement_pdf(
    doc_type,
    agreement_ref,
    effective_date,
    party_a_rep,
    party_b_company,
    party_b_rep,
    party_b_role,
    party_b_country,
    party_b_email,
    commodity_desc,
    contract_qty_mt,
    commission_per_mt,
    paymaster_bank,
    governing_law,
    validity_years
):
    pdf = FPDF(format="A4")
    pdf.set_margins(18, 16, 18)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(24, 58, 55)
    pdf.rect(18, 16, 174, 22, style="F")
    pdf.set_xy(23, 20)
    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(255, 255, 255)
    pdf.cell(0, 7, "KONNECTATRADE", new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(23)
    pdf.set_font("Helvetica", size=8.5)
    pdf.set_text_color(220, 230, 228)
    pdf.cell(0, 5, "International Commodity Trade & Brokerage | Dublin, Ireland | www.konnectatrade.com", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(10)

    # Document Heading
    if doc_type == "NCNDA (Non-Circumvention & Non-Disclosure Agreement)":
        title_text = "NON-CIRCUMVENTION & NON-DISCLOSURE AGREEMENT (NCNDA)"
    elif doc_type == "IMFPA (Irrevocable Master Fee Protection Agreement)":
        title_text = "IRREVOCABLE MASTER FEE PROTECTION AGREEMENT (IMFPA)"
    else:
        title_text = "MASTER NCNDA & IRREVOCABLE FEE PROTECTION AGREEMENT (NCNDA / IMFPA)"

    pdf.set_text_color(20, 20, 20)
    pdf.set_font("Helvetica", "B", 12)
    pdf.multi_cell(0, 6.5, clean_pdf_text(title_text))

    pdf.set_font("Helvetica", size=9.5)
    pdf.set_text_color(80, 80, 80)
    pdf.cell(0, 6, clean_pdf_text(f"Agreement Ref: {agreement_ref}   |   Effective Date: {effective_date}   |   Governing Law: {governing_law}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    # Parties Summary Table (Dark Green Background + Crisp White Font)
    header_style = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=(24, 58, 55))
    dark_green_white_text = FontFace(color=(255, 255, 255), fill_color=(24, 58, 55))
    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=9.5)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=6.5
    ) as table:
        table.row(["PARTY A (INTERMEDIARY / BENEFICIARY)", "PARTY B (COUNTERPARTY / PAYOR / PARTNER)"])
        table.row([
            clean_pdf_text(f"Company: Konnectatrade\nRepresentative: {party_a_rep}\nJurisdiction: Dublin, Ireland\nWeb/Email: www.konnectatrade.com | info@konnectatrade.com"),
            clean_pdf_text(f"Company: {party_b_company}\nRepresentative: {party_b_rep} ({party_b_role})\nJurisdiction: {party_b_country}\nEmail: {party_b_email}")
        ], style=dark_green_white_text)

    pdf.set_draw_color(0, 0, 0)
    pdf.ln(6)

    # Transaction & Fee Terms Box
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 6, "1. TRANSACTION & COMMERCIAL PARAMETERS", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=9.5)
    pdf.set_text_color(35, 35, 35)
    tx_lines = [
        f"- Commodity & Specification: {commodity_desc}",
        f"- Estimated Contract Volume: {contract_qty_mt:,.2f} Metric Tons (MT) (including all rollovers, extensions, and additions)",
    ]
    if "IMFPA" in doc_type:
        total_fee = contract_qty_mt * commission_per_mt
        tx_lines.append(f"- Protected Brokerage Commission: USD ${commission_per_mt:,.2f} per Metric Ton (Total Est. Fee: USD ${total_fee:,.2f})")
        tx_lines.append(f"- Settlement & Paymaster Banking Coordinates: {paymaster_bank}")
    pdf.multi_cell(0, 5.2, clean_pdf_text("\n".join(tx_lines)))
    pdf.ln(4)

    # Operative Clauses
    if "NCNDA" in doc_type:
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(24, 58, 55)
        pdf.cell(0, 6, "2. NON-CIRCUMVENTION & NON-DISCLOSURE COVENANTS (ICC 500/600)", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=9.2)
        pdf.set_text_color(35, 35, 35)
        ncnda_body = (
            f"a) Non-Circumvention: Each Party irrevocably agrees not to directly or indirectly contact, deal with, transact, or enter into any commercial agreement with any buyer, seller, mill, refinery, mandate, or banking source introduced by the other Party without the prior written consent of the introducing Party for a period of {validity_years} years from the Effective Date.\n"
            "b) Non-Disclosure: All commercial offers (SCO/FCO), pricing structures, mill allocations, KYC/CIS packages, and transaction documents exchanged between the Parties are strictly confidential and shall not be disclosed to any third party except on a strict need-to-know banking/compliance basis.\n"
            "c) Rollover Protection: This Agreement applies to the initial transaction and all subsequent renewals, extensions, rollovers, or new contracts between introduced counterparties."
        )
        pdf.multi_cell(0, 5, clean_pdf_text(ncnda_body))
        pdf.ln(4)

    if "IMFPA" in doc_type:
        sec_num = "3" if "NCNDA" in doc_type else "2"
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(24, 58, 55)
        pdf.cell(0, 6, f"{sec_num}. IRREVOCABLE FEE PROTECTION & PAYMENT TERMS", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=9.2)
        pdf.set_text_color(35, 35, 35)
        imfpa_body = (
            f"a) Irrevocable Undertaking: The Payor irrevocably and unconditionally undertakes to pay Konnectatrade a brokerage commission of USD ${commission_per_mt:,.2f} per Metric Ton delivered and settled under the underlying Sale & Purchase Agreement (SPA).\n"
            "b) Simultaneous Settlement: Commission payments shall be disbursed automatically and without set-off, deduction, or delay via SWIFT wire transfer (MT103) simultaneously upon settlement of each tranche/shipment Letter of Credit (DLC/SBLC) or TT payment.\n"
            "c) Binding on Successors & Rollovers: This fee protection is irrevocable, unconditional, and applies equally to all contract extensions, rollovers, and repeat orders between the introduced Buyer and Seller."
        )
        pdf.multi_cell(0, 5, clean_pdf_text(imfpa_body))
        pdf.ln(4)

    # Governing Law & Arbitration
    law_num = "4" if doc_type == "Combined NCNDA + IMFPA Master Agreement" else "3"
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(24, 58, 55)
    pdf.cell(0, 6, f"{law_num}. GOVERNING LAW, ARBITRATION & ELECTRONIC EXECUTION", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=9.2)
    pdf.set_text_color(35, 35, 35)
    law_body = (
        f"This Agreement is governed by and construed in accordance with the laws of {governing_law} and International Chamber of Commerce (ICC) rules. Any dispute arising out of this Agreement that cannot be settled amicably shall be finally resolved under ICC Arbitration rules. Signed copies transmitted electronically (PDF/email) shall be deemed valid and binding originals."
    )
    pdf.multi_cell(0, 5, clean_pdf_text(law_body))
    pdf.ln(8)

    # Signature Blocks (Dark Green Background + Crisp White Font)
    pdf.set_draw_color(220, 230, 228)
    pdf.set_font("Helvetica", size=9.5)
    with pdf.table(
        col_widths=(50, 50),
        text_align=("LEFT", "LEFT"),
        headings_style=header_style,
        borders_layout="ALL",
        line_height=6.5
    ) as sig_table:
        sig_table.row(["ACCEPTED & SIGNED FOR PARTY A", "ACCEPTED & SIGNED FOR PARTY B"])
        sig_table.row([
            clean_pdf_text(f"Entity: Konnectatrade\nName: {party_a_rep}\nTitle: Founder / Managing Director\n\nSignature: ___________________________\nDate: {effective_date}"),
            clean_pdf_text(f"Entity: {party_b_company}\nName: {party_b_rep}\nTitle: {party_b_role}\n\nSignature: ___________________________\nDate: _______________________________")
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
        st.success(f"CRM Bridge: Token-Locked ({len(st.session_state.crm_df)})")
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
    "✍️ Buyer Outreach", 
    "📄 Quotation PDF", 
    "📇 Contact CRM", 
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

# --- TAB 2: BUYER OUTREACH & MESSAGING ---
with tab2:
    st.header("AI Buyer Outreach & Prospecting Messages")
    st.write("Generate tailored B2B outreach messages for global procurement managers and sourcing decision-makers.")

    m_col1, m_col2 = st.columns(2)
    with m_col1:
        buyer_persona = st.selectbox(
            "Target Buyer Persona",
            ["Global Food Importer", "Supermarket Chain Sourcing Director", "Wholesale Grain/Sugar Distributor", "Food Processing Plant Manager"],
            key="buyer_pers"
        )
        target_commodity_msg = st.text_input("Promoted Commodity", value="ICUMSA 45 Sugar / Basmati Rice", key="msg_comm")
    with m_col2:
        outreach_channel = st.selectbox("Outreach Channel", ["LinkedIn Connection Request / InMail", "Cold Email Proposal", "Follow-up Message"], key="out_chan")
        tone = st.selectbox("Tone", ["Professional & Formal", "Direct & Commercial", "Consultative & Value-Driven"], key="out_tone")

    if st.button("Generate Outreach Message", key="btn_outreach"):
        with st.spinner("Drafting high-conversion trade message..."):
            try:
                msg_prompt = f"""
                Draft a professional B2B commodity trading outreach message for Konnectatrade (konnectatrade.com).
- Target Persona: {buyer_persona}
- Promoted Commodity: {target_commodity_msg}
- Channel: {outreach_channel}
- Tone: {tone}
- Business: Connecting verified global suppliers with buyers under secure terms (LC at sight, FOB/CIF).
                Keep it engaging, concise, and structured with a clear call to action.
                """
                response = call_ai_with_failover(msg_prompt)
                st.success("Outreach message generated!")
                st.markdown("---")
                st.markdown(response.text)
            except Exception as e:
                st.error(f"Failed to generate message: {e}")

# --- TAB 3: QUOTATION & PDF GENERATOR ---
with tab3:
    st.header("Professional Trade Quotation & PDF Generator")
    st.write("Generate a branded Konnectatrade PDF quotation ready to send to buyers.")

    crm_opts_q, crm_map_q = get_crm_dropdown_options(st.session_state.crm_df)
    selected_crm_q = st.selectbox(
        "📇 Auto-Fill Buyer from Google Sheet CRM (Optional)",
        crm_opts_q,
        key="q_crm_picker"
    )
    if selected_crm_q != st.session_state.get("last_q_crm_picker"):
        st.session_state.last_q_crm_picker = selected_crm_q
        if selected_crm_q in crm_map_q:
            rec = crm_map_q[selected_crm_q]
            st.session_state["q_client"] = rec.get("Company") or rec.get("Name") or "Global Procurement Corp"
            notes_val = rec.get("Notes", "").strip()
            if notes_val:
                st.session_state["q_spec"] = notes_val

    default_ref = f"KT-{datetime.date.today().strftime('%Y%m%d')}-01"
    today_str = datetime.date.today().strftime("%B %d, %Y")

    if "q_client" not in st.session_state:
        st.session_state["q_client"] = "Global Procurement Corp"
    if "q_spec" not in st.session_state:
        st.session_state["q_spec"] = "Refined White Sugar ICUMSA 45"

    q_col1, q_col2 = st.columns(2)
    with q_col1:
        quote_ref = st.text_input("Quotation Reference No.", value=default_ref, key="q_ref")
        client_name = st.text_input("Buyer / Company Name", key="q_client")
        client_address = st.text_input("Buyer Location / Country", value="Rotterdam, Netherlands", key="q_addr")
        quotation_commodity = st.text_input("Commodity & Specification", key="q_spec")
        origin_port = st.text_input("Origin / Loading Port", value="Santos Port, Brazil", key="q_origin")

    with q_col2:
        packing = st.text_input("Packaging Specification", value="50kg PP Woven Bags with PE Liner", key="q_pack")
        quantity_mt = st.number_input("Quantity (Metric Tons)", min_value=1.0, value=12500.0, step=500.0, key="q_qty")
        unit_price = st.number_input("Unit Price (USD / MT)", min_value=1.0, value=485.00, step=5.0, key="q_price")
        incoterm_q = st.selectbox("Incoterm", ["CIF Destination Port", "FOB Origin Port", "CFR Port of Discharge"], key="q_inc")
        payment_term = st.selectbox(
            "Payment Terms",
            [
                "Irrevocable, Confirmed L/C at Sight (100%)",
                "DLC MT700 at Sight against Shipping Docs",
                "100% TT against Copy of B/L & SGS",
                "25% Advance TT, 75% against B/L Copy"
            ],
            key="q_pay"
        )
        validity_days = st.number_input("Offer Validity (Banking Days)", min_value=1, max_value=30, value=5, key="q_val")

    total_quote_value = quantity_mt * unit_price

    st.markdown("---")
    st.metric(label="Total Quotation Value (USD)", value=f"${total_quote_value:,.2f}")

    pdf_bytes = build_quotation_pdf(
        quote_ref=quote_ref,
        issue_date=today_str,
        client_name=client_name,
        client_address=client_address,
        commodity=quotation_commodity,
        origin_port=origin_port,
        packing=packing,
        quantity_mt=quantity_mt,
        unit_price=unit_price,
        incoterm_q=incoterm_q,
        payment_term=payment_term,
        validity_days=validity_days
    )

    safe_filename = f"Konnectatrade_Quote_{client_name.replace(' ', '_')}_{quote_ref}.pdf"

    st.download_button(
        label="📥 Download Official PDF Quotation (.pdf)",
        data=pdf_bytes,
        file_name=safe_filename,
        mime="application/pdf",
        type="primary",
        key="btn_download_pdf"
    )

# --- TAB 4: LIVE GOOGLE SHEETS CONTACT CRM ---
with tab4:
    st.header("Contact CRM — Live Google Sheets Sync")
    st.write("Connected directly to your **LinkedIn Buyer Database** Google Sheet (`Sheet1`). All new contacts save automatically.")

    if crm_load_error:
        st.error(f"Could not connect to Google Apps Script URL: {crm_load_error}")

    # Top Action Bar
    top_c1, top_c2 = st.columns([3, 1])
    with top_c1:
        if gsheets_connected and webapp_token:
            st.success("✅ Token-Locked Live Sync Active: LinkedIn Buyer Database (Sheet1)")
        elif gsheets_connected:
            st.warning("Live Sync Active — add GSHEET_SECRET_TOKEN in Secrets to enable token verification.")
        else:
            st.warning("Add GSHEET_WEBAPP_URL and GSHEET_SECRET_TOKEN to Streamlit Secrets.")
    with top_c2:
        if st.button("🔄 Refresh from Google Sheet", key="btn_refresh_gsheet"):
            st.session_state.force_reload_crm = True
            st.rerun()

    # Add New Contact Form (Auto-Saves to Google Sheet)
    with st.expander("➕ Add New Buyer or Supplier (Auto-Saves to Google Sheet)", expanded=False):
        with st.form("add_contact_form", clear_on_submit=True):
            f_col1, f_col2, f_col3 = st.columns(3)
            with f_col1:
                new_name = st.text_input("Contact Name *")
                new_company = st.text_input("Company Name *")
            with f_col2:
                new_role = st.text_input("Job Title / Role", placeholder="e.g., Procurement Manager")
                new_category = st.selectbox("Category", ["Buyer", "Supplier / Mill", "Mandate / Broker", "Logistics / Freight"])
            with f_col3:
                new_linkedin = st.text_input("LinkedIn Profile URL or Email", placeholder="https://linkedin.com/in/...")
                new_status = st.selectbox(
                    "Deal Status",
                    ["Prospecting", "KYC / NCNDA Sent", "FCO / Quote Issued", "Active Negotiation", "Contract Signed", "Verified Supplier"]
                )
            new_notes = st.text_input("Notes & Commodity Interest", placeholder="e.g., Interested in 12,500 MT ICUMSA 45 Sugar CIF Rotterdam")

            submitted = st.form_submit_button("Save Contact to Google Sheet", type="primary")
            if submitted:
                if new_company.strip() == "" and new_name.strip() == "":
                    st.warning("Please enter at least a Contact Name or Company Name.")
                else:
                    new_record = {
                        "Name": new_name.strip(),
                        "Company": new_company.strip(),
                        "Role": new_role.strip(),
                        "Category": new_category,
                        "Linked Profile": new_linkedin.strip(),
                        "Status": new_status,
                        "Notes": new_notes.strip()
                    }
                    new_row_df = pd.DataFrame([new_record])
                    st.session_state.crm_df = pd.concat([st.session_state.crm_df, new_row_df], ignore_index=True)

                    if gsheets_connected and webapp_url:
                        try:
                            if len(st.session_state.crm_df) == 1:
                                sync_all_contacts_to_webapp(webapp_url, webapp_token, st.session_state.crm_df)
                            else:
                                add_contact_to_webapp(webapp_url, webapp_token, [new_record[c] for c in EXPECTED_COLS])
                            st.success(f"Saved **{new_name or new_company}** directly to your Google Sheet!")
                            st.session_state.force_reload_crm = True
                            st.rerun()
                        except Exception as save_err:
                            st.error(f"Could not write to Google Sheet: {save_err}")
                    else:
                        st.success(f"Added **{new_name or new_company}** locally (add GSHEET_WEBAPP_URL in Secrets to auto-save).")

    st.markdown("---")

    # Live Search & Filter Controls
    s_col1, s_col2, s_col3 = st.columns([2, 1, 1])
    with s_col1:
        search_term = st.text_input("🔍 Search Contacts", placeholder="Search name, company, commodity in notes...", key="crm_search")
    with s_col2:
        categories_list = ["All Categories"] + sorted(
            [str(x) for x in st.session_state.crm_df["Category"].dropna().unique() if str(x).strip() != ""]
        )
        filter_category = st.selectbox("Filter by Category", categories_list, key="crm_filter_cat")
    with s_col3:
        statuses_list = ["All Statuses"] + sorted(
            [str(x) for x in st.session_state.crm_df["Status"].dropna().unique() if str(x).strip() != ""]
        )
        filter_status = st.selectbox("Filter by Status", statuses_list, key="crm_filter_status")

    # Apply Filters
    filtered_df = st.session_state.crm_df.copy()

    if search_term.strip():
        mask = filtered_df.astype(str).apply(lambda col: col.str.contains(search_term.strip(), case=False, na=False)).any(axis=1)
        filtered_df = filtered_df[mask]

    if filter_category != "All Categories":
        filtered_df = filtered_df[filtered_df["Category"].astype(str) == filter_category]

    if filter_status != "All Statuses":
        filtered_df = filtered_df[filtered_df["Status"].astype(str) == filter_status]

    # Metrics Bar
    m1, m2, m3 = st.columns(3)
    m1.metric("Showing Contacts", f"{len(filtered_df)} of {len(st.session_state.crm_df)}")
    m2.metric("Buyers", int((st.session_state.crm_df["Category"].astype(str) == "Buyer").sum()))
    m3.metric("Suppliers / Mills", int((st.session_state.crm_df["Category"].astype(str).str.contains("Supplier", case=False, na=False)).sum()))

    # Editable Table
    is_filtered = bool(search_term.strip()) or (filter_category != "All Categories") or (filter_status != "All Statuses")

    if is_filtered:
        st.caption("Showing filtered results (clear search/filters to edit cells directly in the Google Sheet table).")
        st.dataframe(filtered_df, use_container_width=True, hide_index=True)
    else:
        st.caption("Edit any cell below or delete rows, then click 'Sync Table Edits to Google Sheet' to save changes.")
        edited_df = st.data_editor(
            st.session_state.crm_df,
            num_rows="dynamic",
            use_container_width=True,
            key="crm_data_editor"
        )
        if st.button("💾 Sync Table Edits to Google Sheet", type="primary", key="btn_sync_table"):
            st.session_state.crm_df = edited_df
            if gsheets_connected and webapp_url:
                try:
                    sync_all_contacts_to_webapp(webapp_url, webapp_token, edited_df)
                    st.success("All table edits synced to your LinkedIn Buyer Database Google Sheet!")
                    st.session_state.force_reload_crm = True
                except Exception as sync_err:
                    st.error(f"Failed to sync edits: {sync_err}")
            else:
                st.warning("Add GSHEET_WEBAPP_URL in Streamlit Secrets first.")

    # Backup Export Buttons
    st.markdown("---")
    d_col1, d_col2 = st.columns(2)
    today_stamp = datetime.date.today().strftime("%Y%m%d")
    with d_col1:
        st.download_button(
            label="📥 Download Backup Excel (.xlsx)",
            data=convert_df_to_excel(st.session_state.crm_df),
            file_name=f"LinkedIn_Buyer_Database_{today_stamp}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="btn_dl_crm_xlsx"
        )
    with d_col2:
        st.download_button(
            label="📥 Download Backup CSV (.csv)",
            data=st.session_state.crm_df.to_csv(index=False).encode("utf-8"),
            file_name=f"LinkedIn_Buyer_Database_{today_stamp}.csv",
            mime="text/csv",
            key="btn_dl_crm_csv"
        )

# --- TAB 5: BROKERAGE COMMISSION, MARGIN & INCOTERMS CALCULATOR ---
with tab5:
    st.header("Brokerage Commission, Margin & Incoterms Calculator")
    st.write("Structure your supplier-to-buyer markup, calculate monthly and annual commission payouts, and model sub-broker splits.")

    c_col1, c_col2 = st.columns(2)

    with c_col1:
        st.subheader("1. Deal Pricing & Commission Markup")
        deal_commodity = st.text_input("Deal Commodity & Terms", value="ICUMSA 45 Sugar — CIF Destination", key="comm_deal_name")
        supplier_net_price = st.number_input("Supplier Net Price ($ / MT)", min_value=1.0, value=475.00, step=1.0, key="comm_sup_price")
        commission_per_mt = st.number_input("Total Brokerage Commission / Markup ($ / MT)", min_value=0.5, value=10.00, step=0.5, key="comm_per_mt")
        buyer_gross_price = supplier_net_price + commission_per_mt
        st.info(f"**Buyer Gross Quote Price:** **${buyer_gross_price:,.2f} / MT**")

    with c_col2:
        st.subheader("2. Shipment Volume & Mandate Split")
        monthly_volume_mt = st.number_input("Shipment Volume per Month (MT)", min_value=100.0, value=12500.0, step=500.0, key="comm_vol_mt")
        contract_months = st.number_input("Contract Duration (Months — 1 for Spot)", min_value=1, max_value=60, value=12, step=1, key="comm_months")
        konnecta_share_pct = st.slider("Konnectatrade Commission Share (%)", min_value=1, max_value=100, value=100, step=1, key="comm_share_pct")

    # Commission Calculations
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

    st.download_button(
        label="📥 Download Deal Commission Sheet (.csv)",
        data=summary_df.to_csv(index=False).encode("utf-8"),
        file_name=f"Konnectatrade_Commission_Sheet_{datetime.date.today().strftime('%Y%m%d')}.csv",
        mime="text/csv",
        key="btn_dl_comm_csv"
    )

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

# --- TAB 6: NCNDA / IMFPA PDF AGREEMENT GENERATOR ---
with tab6:
    st.header("NCNDA & IMFPA Legal Agreement PDF Generator")
    st.write("Generate branded ICC-compliant Non-Circumvention, Non-Disclosure, and Irrevocable Master Fee Protection Agreements.")

    crm_opts_a, crm_map_a = get_crm_dropdown_options(st.session_state.crm_df)
    selected_crm_a = st.selectbox(
        "📇 Auto-Fill Counterparty from Google Sheet CRM (Optional)",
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
            profile_val = rec.get("Linked Profile", "").strip()
            if "@" in profile_val:
                st.session_state["agr_email_b"] = profile_val
            if rec.get("Notes", "").strip():
                st.session_state["agr_comm"] = rec.get("Notes").strip()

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

    default_agr_ref = f"KT-AGR-{datetime.date.today().strftime('%Y%m%d')}-01"
    agr_today = datetime.date.today().strftime("%B %d, %Y")

    a_col1, a_col2 = st.columns(2)
    with a_col1:
        doc_type = st.selectbox(
            "Agreement Type",
            [
                "Combined NCNDA + IMFPA Master Agreement",
                "NCNDA (Non-Circumvention & Non-Disclosure Agreement)",
                "IMFPA (Irrevocable Master Fee Protection Agreement)"
            ],
            key="agr_type"
        )
        agreement_ref = st.text_input("Agreement Reference No.", value=default_agr_ref, key="agr_ref")
        party_a_rep = st.text_input("Konnectatrade Authorized Signatory", value="Jose Francis", key="agr_rep_a")
        governing_law = st.selectbox("Governing Law & Jurisdiction", ["Ireland (Dublin)", "England & Wales (London)", "Switzerland (Zurich - ICC)"], key="agr_law")
        validity_years = st.number_input("Non-Circumvention Protection Period (Years)", min_value=1, max_value=10, value=5, key="agr_years")

    with a_col2:
        party_b_company = st.text_input("Counterparty Company Name *", key="agr_comp_b")
        party_b_rep = st.text_input("Counterparty Signatory Name *", key="agr_rep_b")
        party_b_role = st.text_input("Counterparty Signatory Title", key="agr_role_b")
        party_b_country = st.text_input("Counterparty Country / Jurisdiction", value="Netherlands", key="agr_country_b")
        party_b_email = st.text_input("Counterparty Email Address", key="agr_email_b")

    st.markdown("---")
    t_col1, t_col2, t_col3 = st.columns(3)
    with t_col1:
        agr_commodity = st.text_input("Covered Commodity", key="agr_comm")
    with t_col2:
        agr_qty = st.number_input("Contract Quantity (MT)", min_value=100.0, value=12500.0, step=500.0, key="agr_qty")
    with t_col3:
        agr_comm_mt = st.number_input("Protected Commission ($ / MT)", min_value=0.5, value=10.0, step=0.5, key="agr_comm_mt")

    paymaster_bank = st.text_input(
        "Paymaster / Beneficiary Bank Coordinates (Shown on IMFPA)",
        value="To be nominated by Konnectatrade upon SPA execution (SWIFT MT103 Direct Settlement)",
        key="agr_bank"
    )

    agr_pdf_bytes = build_agreement_pdf(
        doc_type=doc_type,
        agreement_ref=agreement_ref,
        effective_date=agr_today,
        party_a_rep=party_a_rep,
        party_b_company=party_b_company,
        party_b_rep=party_b_rep,
        party_b_role=party_b_role,
        party_b_country=party_b_country,
        party_b_email=party_b_email,
        commodity_desc=agr_commodity,
        contract_qty_mt=agr_qty,
        commission_per_mt=agr_comm_mt,
        paymaster_bank=paymaster_bank,
        governing_law=governing_law,
        validity_years=validity_years
    )

    clean_party_b = party_b_company.replace(" ", "_") if party_b_company.strip() else "Counterparty"
    agr_filename = f"Konnectatrade_Agreement_{clean_party_b}_{agreement_ref}.pdf"

    st.download_button(
        label="📥 Download Signed-Ready Legal Agreement (.pdf)",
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