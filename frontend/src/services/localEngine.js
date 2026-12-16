/**
 * Browser-native fallback Knowledge Engine (IndexedDB + JS extraction/chunking/RAG)
 * Used automatically when SKA is hosted statically over HTTPS without a separate backend server.
 */

const DB_NAME = 'ska_knowledge_db'
const DB_VERSION = 1
const EMBEDDING_DIM = 384
const ALLOWED_EXTENSIONS = new Set(['txt', 'md', 'pdf', 'docx', 'doc'])

const STOPWORDS = new Set([
  'a', 'an', 'and', 'are', 'as', 'at', 'be', 'been', 'by', 'can', 'could',
  'did', 'do', 'does', 'for', 'from', 'had', 'has', 'have', 'how', 'i',
  'in', 'is', 'it', 'its', 'may', 'might', 'of', 'on', 'or', 'shall',
  'should', 'that', 'the', 'their', 'there', 'these', 'they', 'this',
  'those', 'to', 'was', 'were', 'what', 'when', 'where', 'which', 'who',
  'whom', 'why', 'will', 'with', 'would', 'you', 'your',
])

function createHttpError(status, message) {
  const err = new Error(message)
  err.response = {
    status,
    data: {
      success: false,
      message,
      error: message,
    },
  }
  return err
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION)
    request.onupgradeneeded = () => {
      const db = request.result
      if (!db.objectStoreNames.contains('documents')) {
        db.createObjectStore('documents', { keyPath: 'id', autoIncrement: true })
      }
      if (!db.objectStoreNames.contains('chunks')) {
        const chunkStore = db.createObjectStore('chunks', { keyPath: 'chunk_id' })
        chunkStore.createIndex('document_id', 'document_id', { unique: false })
      }
    }
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error || new Error('Failed to open IndexedDB'))
  })
}

async function withStore(storeName, mode, fn) {
  const db = await openDb()
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, mode)
    const store = tx.objectStore(storeName)
    let result
    tx.oncomplete = () => {
      db.close()
      resolve(result)
    }
    tx.onerror = () => {
      db.close()
      reject(tx.error || new Error('IndexedDB transaction failed'))
    }
    tx.onabort = () => {
      db.close()
      reject(tx.error || new Error('IndexedDB transaction aborted'))
    }
    Promise.resolve(fn(store, tx))
      .then((val) => {
        result = val
      })
      .catch((err) => {
        try {
          tx.abort()
        } catch {
          // ignore abort error
        }
        reject(err)
      })
  })
}

function reqToPromise(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

// --- Text Extraction ---

async function decompressStream(bytes, format) {
  if (typeof DecompressionStream === 'undefined') {
    throw new Error('Browser does not support DecompressionStream')
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream(format))
  const buffer = await new Response(stream).arrayBuffer()
  return new Uint8Array(buffer)
}

function readUint16LE(bytes, offset) {
  return bytes[offset] | (bytes[offset + 1] << 8)
}

function readUint32LE(bytes, offset) {
  return (
    (bytes[offset] |
      (bytes[offset + 1] << 8) |
      (bytes[offset + 2] << 16) |
      (bytes[offset + 3] << 24)) >>>
    0
  )
}

async function extractZipEntry(bytes, targetName) {
  // Locate End of Central Directory (PK\x05\x06)
  let eocdOffset = -1
  const minOffset = Math.max(0, bytes.length - 65558)
  for (let i = bytes.length - 22; i >= minOffset; i--) {
    if (
      bytes[i] === 0x50 &&
      bytes[i + 1] === 0x4b &&
      bytes[i + 2] === 0x05 &&
      bytes[i + 3] === 0x06
    ) {
      eocdOffset = i
      break
    }
  }
  if (eocdOffset === -1) {
    throw new Error('Invalid DOCX archive (missing central directory)')
  }

  const cdOffset = readUint32LE(bytes, eocdOffset + 16)
  const totalEntries = readUint16LE(bytes, eocdOffset + 10)
  const decoder = new TextDecoder('utf-8')
  let ptr = cdOffset

  for (let entry = 0; entry < totalEntries && ptr + 46 <= bytes.length; entry++) {
    if (
      bytes[ptr] !== 0x50 ||
      bytes[ptr + 1] !== 0x4b ||
      bytes[ptr + 2] !== 0x01 ||
      bytes[ptr + 3] !== 0x02
    ) {
      break
    }

    const compressionMethod = readUint16LE(bytes, ptr + 10)
    const compressedSize = readUint32LE(bytes, ptr + 20)
    const fileNameLen = readUint16LE(bytes, ptr + 28)
    const extraLen = readUint16LE(bytes, ptr + 30)
    const commentLen = readUint16LE(bytes, ptr + 32)
    const localHeaderOffset = readUint32LE(bytes, ptr + 42)
    const fileName = decoder.decode(bytes.subarray(ptr + 46, ptr + 46 + fileNameLen))

    ptr += 46 + fileNameLen + extraLen + commentLen

    if (fileName === targetName) {
      const lfhNameLen = readUint16LE(bytes, localHeaderOffset + 26)
      const lfhExtraLen = readUint16LE(bytes, localHeaderOffset + 28)
      const dataStart = localHeaderOffset + 30 + lfhNameLen + lfhExtraLen
      const compressedData = bytes.subarray(dataStart, dataStart + compressedSize)

      if (compressionMethod === 0) {
        return compressedData
      }
      if (compressionMethod === 8) {
        return decompressStream(compressedData, 'deflate-raw')
      }
      throw new Error(`Unsupported ZIP compression method: ${compressionMethod}`)
    }
  }

  return null
}

async function extractFromDocxBytes(bytes) {
  const docXmlBytes = await extractZipEntry(bytes, 'word/document.xml')
  if (!docXmlBytes) {
    throw new Error('Could not find word/document.xml inside DOCX file')
  }

  const xmlText = new TextDecoder('utf-8').decode(docXmlBytes)
  const doc = new DOMParser().parseFromString(xmlText, 'application/xml')
  const paragraphs = []
  const pNodes = doc.getElementsByTagNameNS('*', 'p')

  for (let i = 0; i < pNodes.length; i++) {
    const pNode = pNodes[i]
    const tNodes = pNode.getElementsByTagNameNS('*', 't')
    let line = ''
    for (let j = 0; j < tNodes.length; j++) {
      line += tNodes[j].textContent || ''
    }
    const trimmed = line.trim()
    if (trimmed) {
      paragraphs.push(trimmed)
    }
  }

  return paragraphs.join('\n\n')
}

function decodePdfLiteralString(raw) {
  let out = ''
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i]
    if (ch !== '\\') {
      out += ch
      continue
    }
    i++
    if (i >= raw.length) break
    const esc = raw[i]
    if (esc === 'n') out += '\n'
    else if (esc === 'r') out += '\r'
    else if (esc === 't') out += '\t'
    else if (esc === 'b') out += '\b'
    else if (esc === 'f') out += '\f'
    else if (esc === '(' || esc === ')' || esc === '\\') out += esc
    else if (esc === '\r' || esc === '\n') {
      if (esc === '\r' && raw[i + 1] === '\n') i++
    } else if (esc >= '0' && esc <= '7') {
      let oct = esc
      for (let k = 0; k < 2 && i + 1 < raw.length && raw[i + 1] >= '0' && raw[i + 1] <= '7'; k++) {
        i++
        oct += raw[i]
      }
      out += String.fromCharCode(parseInt(oct, 8))
    } else {
      out += esc
    }
  }
  return out
}

function decodePdfHexString(hex) {
  const cleaned = hex.replace(/\s+/g, '')
  if (!cleaned) return ''
  const padded = cleaned.length % 2 === 1 ? `${cleaned}0` : cleaned
  const bytes = new Uint8Array(padded.length / 2)
  for (let i = 0; i < padded.length; i += 2) {
    bytes[i / 2] = parseInt(padded.slice(i, i + 2), 16)
  }
  if (bytes.length >= 2 && bytes[0] === 0xfe && bytes[1] === 0xff) {
    let out = ''
    for (let i = 2; i + 1 < bytes.length; i += 2) {
      out += String.fromCharCode((bytes[i] << 8) | bytes[i + 1])
    }
    return out
  }
  return new TextDecoder('latin1').decode(bytes)
}

function extractPdfOperatorsText(content) {
  const parts = []
  const btBlocks = content.match(/BT[\s\S]*?ET/g) || [content]

  for (const block of btBlocks) {
    // Match TJ arrays [(...) -20 (...)] TJ or Tj (...) Tj
    const tjArrayRegex = /\[((?:[^[\]]|\n)*?)\]\s*TJ/g
    let match
    let matchedAny = false

    while ((match = tjArrayRegex.exec(block)) !== null) {
      matchedAny = true
      const inner = match[1]
      const tokenRegex = /\(((?:\\.|[^\\()])*)\)|<([0-9A-Fa-f\s]+)>/g
      let tMatch
      let line = ''
      while ((tMatch = tokenRegex.exec(inner)) !== null) {
        if (tMatch[1] !== undefined) line += decodePdfLiteralString(tMatch[1])
        else if (tMatch[2] !== undefined) line += decodePdfHexString(tMatch[2])
      }
      if (line.trim()) parts.push(line)
    }

    const tjRegex = /\(((?:\\.|[^\\()])*)\)\s*(?:Tj|'|")|<([0-9A-Fa-f\s]+)>\s*(?:Tj|'|")/g
    while ((match = tjRegex.exec(block)) !== null) {
      matchedAny = true
      const text = match[1] !== undefined ? decodePdfLiteralString(match[1]) : decodePdfHexString(match[2])
      if (text.trim()) parts.push(text)
    }

    if (matchedAny) {
      parts.push('\n')
    }
  }

  return parts.join(' ').replace(/ *\n */g, '\n').trim()
}

async function extractFromPdfBytes(bytes) {
  const latin1 = new TextDecoder('latin1').decode(bytes)
  const extracted = []
  let pos = 0

  while (pos < latin1.length) {
    const streamIdx = latin1.indexOf('stream', pos)
    if (streamIdx === -1) break

    // Inspect preceding object dictionary
    const dictStart = Math.max(0, streamIdx - 600)
    const dictText = latin1.slice(dictStart, streamIdx)

    let dataStart = streamIdx + 6
    if (latin1[dataStart] === '\r' && latin1[dataStart + 1] === '\n') dataStart += 2
    else if (latin1[dataStart] === '\n' || latin1[dataStart] === '\r') dataStart += 1

    const endStreamIdx = latin1.indexOf('endstream', dataStart)
    if (endStreamIdx === -1) break

    let dataEnd = endStreamIdx
    while (dataEnd > dataStart && (latin1[dataEnd - 1] === '\n' || latin1[dataEnd - 1] === '\r')) {
      dataEnd--
    }

    const rawStreamBytes = bytes.subarray(dataStart, dataEnd)
    let streamText = ''

    if (/\/FlateDecode/.test(dictText)) {
      try {
        const decompressed = await decompressStream(rawStreamBytes, 'deflate')
        streamText = new TextDecoder('latin1').decode(decompressed)
      } catch {
        try {
          const decompressedRaw = await decompressStream(rawStreamBytes, 'deflate-raw')
          streamText = new TextDecoder('latin1').decode(decompressedRaw)
        } catch {
          streamText = ''
        }
      }
    } else if (!/\/Image|\/DCTDecode|\/JPXDecode/.test(dictText)) {
      streamText = latin1.slice(dataStart, dataEnd)
    }

    if (streamText && /BT[\s\S]*?ET|\)\s*Tj|\]\s*TJ/.test(streamText)) {
      const text = extractPdfOperatorsText(streamText)
      if (text) extracted.push(text)
    }

    pos = endStreamIdx + 9
  }

  // Fallback for uncompressed PDFs without standard stream boundaries
  if (extracted.length === 0) {
    const fallback = extractPdfOperatorsText(latin1)
    if (fallback) extracted.push(fallback)
  }

  return extracted
    .join('\n\n')
    .replace(/[^\x09\x0A\x0D\x20-\x7E\u00A0-\uFFFF]/g, ' ')
    .trim()
}

async function extractTextFromFile(file, fileType) {
  if (fileType === 'txt' || fileType === 'md') {
    return file.text()
  }

  const buffer = await file.arrayBuffer()
  const bytes = new Uint8Array(buffer)

  if (fileType === 'docx') {
    return extractFromDocxBytes(bytes)
  }

  if (fileType === 'pdf') {
    return extractFromPdfBytes(bytes)
  }

  if (fileType === 'doc') {
    // OOXML renamed to .doc
    if (bytes.length >= 4 && bytes[0] === 0x50 && bytes[1] === 0x4b && bytes[2] === 0x03 && bytes[3] === 0x04) {
      return extractFromDocxBytes(bytes)
    }
    // Legacy OLE2 binary .doc
    if (bytes.length >= 4 && bytes[0] === 0xd0 && bytes[1] === 0xcf && bytes[2] === 0x11 && bytes[3] === 0xe0) {
      throw new Error(
        'Legacy binary .doc files cannot be parsed directly. Please convert the file to .docx, .pdf, or .txt.'
      )
    }
    const rawText = await file.text()
    if (rawText.trimStart().startsWith('{\\rtf')) {
      return rawText
        .replace(/\\[a-zA-Z]+-?\d* ?/g, ' ')
        .replace(/[{}]/g, '')
        .trim()
    }
    return rawText
  }

  throw new Error(`Unsupported file type: ${fileType}`)
}

// --- Chunking ---

function cleanText(text) {
  return text
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(/[^\S\n]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

function simpleChunking(text, chunkSize, overlap) {
  const chunks = []
  let start = 0
  const len = text.length

  while (start < len) {
    const prevStart = start
    let end = Math.min(start + chunkSize, len)

    if (end < len) {
      const breakPoint = text.lastIndexOf(' ', end)
      if (breakPoint > start) {
        end = breakPoint
      }
    }

    const chunk = text.slice(start, end).trim()
    if (chunk) chunks.push(chunk)

    if (end >= len) break

    let nextStart = overlap > 0 ? end - overlap : end
    if (nextStart <= prevStart) nextStart = end
    start = nextStart
  }

  return chunks
}

function splitLongParagraph(para, chunkSize, overlap) {
  const sentences = para.split(/(?<=[.!?])\s+/)
  if (sentences.length <= 1) {
    return simpleChunking(para, chunkSize, overlap)
  }

  const parts = []
  let current = ''

  for (const rawSentence of sentences) {
    const sentence = rawSentence.trim()
    if (!sentence) continue

    if (sentence.length > chunkSize) {
      if (current) {
        parts.push(current.trim())
        current = ''
      }
      parts.push(...simpleChunking(sentence, chunkSize, overlap))
      continue
    }

    if (current && current.length + 1 + sentence.length > chunkSize) {
      parts.push(current.trim())
      if (overlap > 0 && current.length > overlap) {
        let overlapText = current.slice(-overlap)
        const spaceIdx = overlapText.indexOf(' ')
        if (spaceIdx !== -1 && spaceIdx + 1 < overlapText.length) {
          overlapText = overlapText.slice(spaceIdx + 1)
        }
        current = `${overlapText} ${sentence}`
      } else {
        current = sentence
      }
    } else {
      current = current ? `${current} ${sentence}` : sentence
    }
  }

  if (current) parts.push(current.trim())
  return parts
}

function chunkText(rawText, chunkSize = 700, overlap = 100) {
  if (!rawText || !rawText.trim()) return []
  const text = cleanText(rawText)
  const rawParagraphs = text
    .split(/\n\n+/)
    .map((p) => p.trim())
    .filter(Boolean)

  const units = []
  for (const para of rawParagraphs) {
    if (para.length > chunkSize) {
      units.push(...splitLongParagraph(para, chunkSize, overlap))
    } else {
      units.push(para)
    }
  }

  const chunks = []
  let currentChunk = ''

  for (const unit of units) {
    if (currentChunk && currentChunk.length + 2 + unit.length > chunkSize) {
      chunks.push(currentChunk.trim())
      if (overlap > 0 && currentChunk.length > overlap) {
        let overlapText = currentChunk.slice(-overlap)
        const sentences = overlapText.split(/(?<=[.!?])\s+/)
        if (sentences.length > 1) {
          overlapText = sentences.slice(1).join(' ')
        } else {
          const spaceIdx = overlapText.indexOf(' ')
          if (spaceIdx !== -1 && spaceIdx + 1 < overlapText.length) {
            overlapText = overlapText.slice(spaceIdx + 1)
          }
        }
        currentChunk = `${overlapText} ${unit}`.trim()
        if (currentChunk.length > chunkSize) {
          currentChunk = unit
        }
      } else {
        currentChunk = unit
      }
    } else {
      currentChunk = currentChunk ? `${currentChunk}\n\n${unit}` : unit
    }
  }

  if (currentChunk) chunks.push(currentChunk.trim())

  if (chunks.length < 2 && text.length > chunkSize) {
    return simpleChunking(text, chunkSize, overlap)
  }

  return chunks
}

// --- Hashing Embeddings (384-dim) ---

function hashFeature(str) {
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  for (let i = 0; i < str.length; i++) {
    const code = str.charCodeAt(i)
    h1 ^= code
    h1 = Math.imul(h1, 0x01000193)
    h2 ^= code + (i & 0xff)
    h2 = Math.imul(h2, 0x85ebca6b)
  }
  const bucket = (h1 >>> 0) % EMBEDDING_DIM
  const sign = (h2 & 1) === 1 ? 1.0 : -1.0
  return { bucket, sign }
}

function addWeightedFeature(vec, feature, weight) {
  const { bucket, sign } = hashFeature(feature)
  vec[bucket] += sign * weight
}

function embedText(text) {
  const tokens = (text || '').toLowerCase().match(/[a-z0-9]+/g) || []
  const vec = new Float32Array(EMBEDDING_DIM)
  if (tokens.length === 0) return vec

  const contentTokens = tokens.filter((t) => !STOPWORDS.has(t))
  const unigramCounts = new Map()
  for (const tok of tokens) {
    unigramCounts.set(tok, (unigramCounts.get(tok) || 0) + 1)
  }

  for (const [tok, count] of unigramCounts.entries()) {
    const baseWeight = STOPWORDS.has(tok) ? 0.2 : 1.0
    addWeightedFeature(vec, `w:${tok}`, baseWeight * (1.0 + Math.log(count)))
  }

  const bigramSrc = contentTokens.length >= 2 ? contentTokens : tokens
  const bigramCounts = new Map()
  for (let i = 0; i < bigramSrc.length - 1; i++) {
    const bg = `${bigramSrc[i]}_${bigramSrc[i + 1]}`
    bigramCounts.set(bg, (bigramCounts.get(bg) || 0) + 1)
  }
  for (const [bg, count] of bigramCounts.entries()) {
    addWeightedFeature(vec, `b:${bg}`, 0.8 * (1.0 + Math.log(count)))
  }

  for (const tok of new Set(contentTokens)) {
    if (tok.length >= 5) {
      const padded = `<${tok}>`
      for (let i = 0; i <= padded.length - 4; i++) {
        addWeightedFeature(vec, `c:${padded.slice(i, i + 4)}`, 0.3)
      }
    }
  }

  let sumSq = 0
  for (let i = 0; i < EMBEDDING_DIM; i++) {
    sumSq += vec[i] * vec[i]
  }
  const norm = Math.sqrt(sumSq)
  if (norm > 0) {
    for (let i = 0; i < EMBEDDING_DIM; i++) {
      vec[i] /= norm
    }
  }
  return vec
}

function squaredL2Distance(a, b) {
  let sum = 0
  for (let i = 0; i < EMBEDDING_DIM; i++) {
    const diff = a[i] - b[i]
    sum += diff * diff
  }
  return sum
}

// --- RAG Synthesis ---

function synthesizeAnswer(query, chunks) {
  if (!chunks || chunks.length === 0) {
    return "I couldn't find relevant information to answer your question."
  }

  const allQueryTokens = (query || '').toLowerCase().match(/[a-z0-9]+/g) || []
  let queryKeywords = new Set(allQueryTokens.filter((t) => !STOPWORDS.has(t)))
  if (queryKeywords.size === 0) queryKeywords = new Set(allQueryTokens)

  const scoredSentences = []
  const seen = new Set()

  chunks.forEach((chunk, chunkRank) => {
    const chunkSim = Number(chunk.similarity || 0)
    const rawSentences = (chunk.content || '').split(/(?<=[.!?])\s+|\n+/)

    for (const raw of rawSentences) {
      const sentence = raw.replace(/\s+/g, ' ').trim()
      if (sentence.length < 15) continue

      const normKey = sentence.toLowerCase().replace(/[.!?]+$/, '')
      if (seen.has(normKey)) continue
      seen.add(normKey)

      const sentenceTokens = new Set(normKey.match(/[a-z0-9]+/g) || [])
      if (sentenceTokens.size === 0) continue

      let exactMatches = 0
      let stemMatches = 0
      for (const qw of queryKeywords) {
        if (sentenceTokens.has(qw)) {
          exactMatches++
        } else if (qw.length >= 4) {
          const prefix = qw.slice(0, 4)
          for (const st of sentenceTokens) {
            if (st.length >= 4 && st.startsWith(prefix)) {
              stemMatches++
              break
            }
          }
        }
      }

      const keywordScore = (exactMatches + 0.5 * stemMatches) / Math.max(queryKeywords.size, 1)
      const combinedScore = keywordScore * 2.0 + chunkSim - chunkRank * 0.03
      scoredSentences.push({ sentence, combinedScore })
    }
  })

  if (scoredSentences.length === 0) {
    const fallback = (chunks[0].content || '').slice(0, 500).trim()
    return fallback && !/[.!?]$/.test(fallback) ? `${fallback}.` : fallback
  }

  scoredSentences.sort((a, b) => b.combinedScore - a.combinedScore)

  const answerSentences = []
  let totalLen = 0
  const maxLen = 650

  for (const item of scoredSentences) {
    let s = item.sentence
    if (!/[.!?]$/.test(s)) s += '.'
    if (answerSentences.length > 0 && totalLen + s.length + 1 > maxLen) break
    answerSentences.push(s)
    totalLen += s.length + 1
    if (answerSentences.length >= 3) break
  }

  return answerSentences.join(' ')
}

// --- Public API Mirrors ---

export async function localHealth() {
  const stats = await localGetStatistics()
  return {
    status: 200,
    data: {
      status: 'healthy',
      mode: 'browser',
      database: 'indexeddb',
      upload_folder: true,
      embedding_backend: 'browser-hash-v2',
      vector_db: stats.data.vector_db,
    },
  }
}

export async function localUploadDocument(file) {
  if (!file) throw createHttpError(400, 'No file provided')

  const originalName = file.name || 'document.txt'
  const ext = originalName.includes('.') ? originalName.split('.').pop().toLowerCase() : ''
  if (!ALLOWED_EXTENSIONS.has(ext)) {
    throw createHttpError(
      400,
      `File type not allowed. Allowed types: ${Array.from(ALLOWED_EXTENSIONS).join(', ')}`
    )
  }

  if (file.size === 0) {
    throw createHttpError(400, 'The selected file is empty (0 bytes).')
  }

  let textContent = ''
  try {
    textContent = await extractTextFromFile(file, ext)
  } catch (err) {
    throw createHttpError(422, err.message || 'Failed to extract text from file')
  }

  if (!textContent || !textContent.trim()) {
    throw createHttpError(
      422,
      'No text content extracted from file. Scanned image-only PDFs require OCR.'
    )
  }

  const chunks = chunkText(textContent)
  if (chunks.length === 0) {
    throw createHttpError(422, 'No text chunks created from file')
  }

  const docRecord = {
    filename: originalName,
    file_type: ext,
    upload_date: new Date().toISOString(),
    file_size: file.size,
    num_chunks: chunks.length,
    status: 'processed',
  }

  const documentId = await withStore('documents', 'readwrite', (store) =>
    reqToPromise(store.add(docRecord))
  )

  await withStore('chunks', 'readwrite', (store) => {
    chunks.forEach((content, idx) => {
      const vec = embedText(content)
      store.put({
        chunk_id: `${documentId}_${idx}_${Math.random().toString(36).slice(2, 10)}`,
        document_id: documentId,
        chunk_index: idx,
        content,
        embedding: Array.from(vec),
      })
    })
  })

  return {
    status: 200,
    data: {
      success: true,
      message: 'Document uploaded and processed successfully',
      document_id: documentId,
      filename: originalName,
      num_chunks: chunks.length,
    },
  }
}

export async function localListDocuments() {
  const docs = await withStore('documents', 'readonly', (store) => reqToPromise(store.getAll()))
  docs.sort((a, b) => new Date(b.upload_date) - new Date(a.upload_date))
  return {
    status: 200,
    data: {
      documents: docs,
      total: docs.length,
    },
  }
}

export async function localGetDocumentDetails(docId) {
  const doc = await withStore('documents', 'readonly', (store) => reqToPromise(store.get(docId)))
  if (!doc) throw createHttpError(404, 'Document not found')

  const chunks = await withStore('chunks', 'readonly', (store) => {
    const index = store.index('document_id')
    return reqToPromise(index.getAll(docId))
  })

  chunks.sort((a, b) => a.chunk_index - b.chunk_index)

  return {
    status: 200,
    data: {
      ...doc,
      chunks: chunks.map((c) => ({
        chunk_id: c.chunk_id,
        chunk_index: c.chunk_index,
        content: c.content,
        content_length: c.content.length,
      })),
    },
  }
}

export async function localDeleteDocument(docId) {
  const doc = await withStore('documents', 'readonly', (store) => reqToPromise(store.get(docId)))
  if (!doc) throw createHttpError(404, 'Document not found')

  const chunks = await withStore('chunks', 'readonly', (store) => {
    const index = store.index('document_id')
    return reqToPromise(index.getAllKeys(docId))
  })

  await withStore('chunks', 'readwrite', (store) => {
    for (const key of chunks) {
      store.delete(key)
    }
  })

  await withStore('documents', 'readwrite', (store) => reqToPromise(store.delete(docId)))

  return {
    status: 200,
    data: {
      success: true,
      message: `Document ${docId} deleted successfully`,
    },
  }
}

export async function localQueryKnowledge(query, topK = 5, filterDocs = null) {
  const started = performance.now()
  const trimmed = (query || '').trim()
  if (!trimmed) throw createHttpError(400, 'Query cannot be empty')

  const docs = await withStore('documents', 'readonly', (store) => reqToPromise(store.getAll()))
  const docMap = new Map(docs.map((d) => [d.id, d.filename]))
  const filterSet = Array.isArray(filterDocs) && filterDocs.length > 0 ? new Set(filterDocs) : null

  const allChunks = await withStore('chunks', 'readonly', (store) => reqToPromise(store.getAll()))
  const candidates = filterSet ? allChunks.filter((c) => filterSet.has(c.document_id)) : allChunks

  if (candidates.length === 0) {
    return {
      status: 200,
      data: {
        answer:
          'I could not find relevant information to answer your query. Please try rephrasing or upload more documents.',
        sources: [],
        confidence: 0.0,
        processing_time: (performance.now() - started) / 1000,
      },
    }
  }

  const queryVec = embedText(trimmed)
  const scored = candidates.map((c) => {
    const chunkVec = new Float32Array(c.embedding)
    const dist = squaredL2Distance(queryVec, chunkVec)
    const similarity = 1.0 / (1.0 + dist)
    return {
      chunk_id: c.chunk_id,
      document_id: c.document_id,
      filename: docMap.get(c.document_id) || 'Unknown',
      content: c.content,
      chunk_index: c.chunk_index,
      similarity,
    }
  })

  scored.sort((a, b) => b.similarity - a.similarity)
  const topChunks = scored.slice(0, Math.max(1, Math.min(topK, 50)))

  const cleanedChunks = topChunks.slice(0, 5).map((c) => ({
    ...c,
    content: c.content.replace(/\s+/g, ' ').trim(),
  }))

  const answerText = synthesizeAnswer(trimmed, cleanedChunks)
  const sourceScores = new Map()
  for (const chunk of cleanedChunks) {
    const prev = sourceScores.get(chunk.filename)
    if (prev === undefined || chunk.similarity > prev) {
      sourceScores.set(chunk.filename, chunk.similarity)
    }
  }
  const sourceSummary = Array.from(sourceScores.entries())
    .slice(0, 3)
    .map(([name, sim]) => `${name} (${Math.round(sim * 100)}%)`)
    .join(', ')

  const answer = sourceSummary ? `${answerText}\n\nSources: ${sourceSummary}` : answerText
  const avgSim = topChunks.reduce((acc, c) => acc + c.similarity, 0) / topChunks.length
  const confidence = Math.min(avgSim * 1.2, 1.0)

  return {
    status: 200,
    data: {
      answer,
      sources: topChunks.map((c) => ({
        document_id: c.document_id,
        filename: c.filename,
        content: c.content.length > 300 ? `${c.content.slice(0, 300)}...` : c.content,
        similarity: c.similarity,
      })),
      confidence,
      processing_time: (performance.now() - started) / 1000,
      num_sources: topChunks.length,
    },
  }
}

export async function localSearchDocuments(keywords, filterDocs = null) {
  const trimmed = (keywords || '').trim()
  if (!trimmed) throw createHttpError(400, 'Keywords cannot be empty')

  const docs = await withStore('documents', 'readonly', (store) => reqToPromise(store.getAll()))
  const docMap = new Map(docs.map((d) => [d.id, d.filename]))
  const filterSet = Array.isArray(filterDocs) && filterDocs.length > 0 ? new Set(filterDocs) : null

  const allChunks = await withStore('chunks', 'readonly', (store) => reqToPromise(store.getAll()))
  const candidates = filterSet ? allChunks.filter((c) => filterSet.has(c.document_id)) : allChunks

  const terms = trimmed
    .toLowerCase()
    .split(/\s+/)
    .filter((t) => t.length >= 2)
  const searchTerms = terms.length > 0 ? terms : [trimmed.toLowerCase()]
  const keywordVec = embedText(trimmed)

  const docResults = new Map()
  const seenChunks = new Set()

  const addMatch = (chunk, similarity) => {
    if (seenChunks.has(chunk.chunk_id)) return
    seenChunks.add(chunk.chunk_id)
    if (!docResults.has(chunk.document_id)) {
      docResults.set(chunk.document_id, {
        document_id: chunk.document_id,
        filename: docMap.get(chunk.document_id) || 'Unknown',
        matches: [],
      })
    }
    const snippet =
      chunk.content.length > 220 ? `${chunk.content.slice(0, 220)}...` : chunk.content
    docResults.get(chunk.document_id).matches.push({
      chunk_id: chunk.chunk_id,
      content: snippet,
      similarity,
    })
  }

  for (const chunk of candidates) {
    const lower = chunk.content.toLowerCase()
    const matchedCount = searchTerms.filter((t) => lower.includes(t)).length
    if (matchedCount > 0) {
      const score = Math.min(0.95, 0.65 + 0.3 * (matchedCount / searchTerms.length))
      addMatch(chunk, score)
    }
  }

  const vectorScored = candidates
    .map((chunk) => {
      const dist = squaredL2Distance(keywordVec, new Float32Array(chunk.embedding))
      return { chunk, similarity: 1.0 / (1.0 + dist) }
    })
    .sort((a, b) => b.similarity - a.similarity)
    .slice(0, 10)

  for (const item of vectorScored) {
    addMatch(item.chunk, item.similarity)
  }

  return {
    status: 200,
    data: {
      results: Array.from(docResults.values()),
      total_documents: docResults.size,
    },
  }
}

export async function localGetStatistics() {
  const docs = await withStore('documents', 'readonly', (store) => reqToPromise(store.getAll()))
  const chunks = await withStore('chunks', 'readonly', (store) => reqToPromise(store.getAll()))

  const statusBreakdown = {}
  let totalBytes = 0
  for (const doc of docs) {
    statusBreakdown[doc.status] = (statusBreakdown[doc.status] || 0) + 1
    totalBytes += Number(doc.file_size || 0)
  }

  return {
    status: 200,
    data: {
      total_documents: docs.length,
      status_breakdown: statusBreakdown,
      total_chunks: chunks.length,
      total_storage_bytes: totalBytes,
      total_storage_mb: Number((totalBytes / (1024 * 1024)).toFixed(2)),
      vector_db: {
        total_vectors: chunks.length,
        dimension: EMBEDDING_DIM,
        index_type: 'Browser Vector Index (IndexedDB)',
      },
    },
  }
}

export async function localClearAllData() {
  await withStore('chunks', 'readwrite', (store) => reqToPromise(store.clear()))
  await withStore('documents', 'readwrite', (store) => reqToPromise(store.clear()))
  return {
    status: 200,
    data: {
      success: true,
      message: 'All data cleared.',
    },
  }
}
