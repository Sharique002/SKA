"""
Text extraction service for various file types
"""
import os
from typing import Optional


def extract_text(file_path: str, file_type: str) -> str:
    """
    Extract text content from various file types
    
    Args:
        file_path: Path to the file
        file_type: Type of file (txt, pdf, docx, etc.)
    
    Returns:
        Extracted text content
    """
    file_type = (file_type or '').lower().lstrip('.')
    try:
        if file_type in ('txt', 'md'):
            return extract_from_txt(file_path)
        elif file_type == 'pdf':
            return extract_from_pdf(file_path)
        elif file_type == 'docx':
            return extract_from_docx(file_path)
        elif file_type == 'doc':
            return extract_from_doc(file_path)
        else:
            raise ValueError(f"Unsupported file type: {file_type}")
    except Exception as e:
        raise Exception(f"Error extracting text from {file_type}: {str(e)}")


def extract_from_txt(file_path: str) -> str:
    """Extract text from plain text or markdown files"""
    for encoding in ('utf-8-sig', 'utf-8', 'latin-1'):
        try:
            with open(file_path, 'r', encoding=encoding) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
        return f.read()


def extract_from_pdf(file_path: str) -> str:
    """Extract text from PDF files"""
    try:
        import PyPDF2

        text = []
        with open(file_path, 'rb') as f:
            pdf_reader = PyPDF2.PdfReader(f)
            if pdf_reader.is_encrypted:
                try:
                    pdf_reader.decrypt('')
                except Exception:
                    raise ValueError("PDF is password-protected and cannot be read")

            for page in pdf_reader.pages:
                page_text = page.extract_text()
                if page_text and page_text.strip():
                    text.append(page_text.strip())

        return '\n\n'.join(text)
    except Exception as e:
        raise Exception(f"Error reading PDF: {str(e)}")


def extract_from_docx(file_path: str) -> str:
    """Extract text from DOCX files"""
    try:
        from docx import Document

        doc = Document(file_path)
        text = []

        # Extract paragraphs
        for paragraph in doc.paragraphs:
            if paragraph.text.strip():
                text.append(paragraph.text.strip())

        # Extract text from tables
        for table in doc.tables:
            for row in table.rows:
                row_cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if row_cells:
                    text.append(' | '.join(row_cells))

        return '\n\n'.join(text)
    except Exception as e:
        raise Exception(f"Error reading DOCX: {str(e)}")


def extract_from_doc(file_path: str) -> str:
    """Extract text from .doc files (OOXML/text/RTF fallback, with clear error for binary OLE2)."""
    with open(file_path, 'rb') as f:
        header = f.read(8)

    # Some .doc files are actually OOXML ZIP archives
    if header.startswith(b'PK\x03\x04'):
        return extract_from_docx(file_path)

    # Legacy OLE2 binary Word document
    if header.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        raise ValueError(
            "Legacy binary .doc files cannot be parsed directly. "
            "Please save or convert the file to .docx, .pdf, or .txt."
        )

    # Plain-text or RTF saved with .doc extension
    raw_text = extract_from_txt(file_path)
    if raw_text.lstrip().startswith('{\\rtf'):
        import re
        stripped = re.sub(r'\\[a-zA-Z]+-?\d* ?', ' ', raw_text)
        stripped = re.sub(r'[{}]', '', stripped)
        return stripped.strip()
    return raw_text



