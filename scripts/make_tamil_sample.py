"""Generates a short synthetic Tamil-language contract for manual testing
of the Tamil ingestion preprocessing (services/document_translation_service.py).
Not part of the app itself - a one-off fixture generator."""
import os
from docx import Document

doc = Document()
doc.add_heading("சேவை ஒப்பந்தம்", level=1)

sections = [
    ("இரகசியத்தன்மை",
     "இந்த ஒப்பந்தத்தின் கீழ், ஒவ்வொரு தரப்பினரும் மற்ற தரப்பினரிடமிருந்து பெறப்பட்ட "
     "அனைத்து இரகசிய தகவல்களையும் கண்டிப்பாக ரகசியமாக வைத்திருக்க வேண்டும். இந்த "
     "தகவல்களை முன் எழுத்துப்பூர்வ ஒப்புதல் இல்லாமல் மூன்றாம் தரப்பினருக்கு "
     "வெளியிடக்கூடாது."),
    ("ஒப்பந்த முடிவு",
     "எந்தவொரு தரப்பினரும் மற்றொரு தரப்பினருக்கு முப்பது நாட்கள் முன்னதாக "
     "எழுத்துப்பூர்வ அறிவிப்பு அளித்து இந்த ஒப்பந்தத்தை முடிவுக்குக் கொண்டுவரலாம். "
     "ஒப்பந்த மீறல் ஏற்பட்டால், உடனடியாக ஒப்பந்தத்தை ரத்து செய்யலாம்."),
    ("கட்டண விதிமுறைகள்",
     "வாடிக்கையாளர் ஒவ்வொரு மாதமும் விவரப்பட்டியல் பெற்ற முப்பது நாட்களுக்குள் "
     "நிலுவைத் தொகையை செலுத்த வேண்டும். தாமதமான கட்டணங்களுக்கு மாதத்திற்கு "
     "இரண்டு சதவீதம் அபராதம் விதிக்கப்படும்."),
    ("நிர்வாக சட்டம்",
     "இந்த ஒப்பந்தம் இந்திய சட்டங்களுக்கு உட்பட்டு நிர்வகிக்கப்படும் மற்றும் "
     "விளக்கப்படும். இந்த ஒப்பந்தம் தொடர்பான அனைத்து சர்ச்சைகளும் சென்னை "
     "நீதிமன்றங்களின் பிரத்யேக அதிகார வரம்பிற்கு உட்பட்டதாக இருக்கும்."),
]

for title, body in sections:
    doc.add_heading(title, level=2)
    doc.add_paragraph(body)

out_dir = os.path.join(os.path.dirname(__file__), "..", "tamil")
os.makedirs(out_dir, exist_ok=True)
out_path = os.path.join(out_dir, "tamil_test_contract.docx")
doc.save(out_path)
print("wrote", os.path.abspath(out_path))
