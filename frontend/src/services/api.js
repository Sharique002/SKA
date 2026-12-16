import axios from 'axios'
import {
  localClearAllData,
  localDeleteDocument,
  localGetDocumentDetails,
  localGetStatistics,
  localHealth,
  localListDocuments,
  localQueryKnowledge,
  localSearchDocuments,
  localUploadDocument,
} from './localEngine'

const isLocalHost =
  typeof window !== 'undefined' &&
  (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1')

const hasConfiguredApi = Boolean(import.meta.env.VITE_API_URL)
const useBrowserEngine =
  typeof window !== 'undefined' &&
  !import.meta.env.DEV &&
  !hasConfiguredApi &&
  !isLocalHost

// Determine API base URL based on environment
const defaultProdUrl =
  typeof window !== 'undefined'
    ? `http://${window.location.hostname === 'localhost' ? '127.0.0.1' : window.location.hostname}:5000/api`
    : 'http://127.0.0.1:5000/api'

let API_BASE_URL = defaultProdUrl

// If running in development with vite, use the proxy
if (import.meta.env.DEV) {
  API_BASE_URL = '/api'
}

// Override with environment variable if set
if (import.meta.env.VITE_API_URL) {
  API_BASE_URL = import.meta.env.VITE_API_URL
}

console.log('[API] Mode:', useBrowserEngine ? 'Browser IndexedDB Engine' : API_BASE_URL)

const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 120000,
})

export const isBrowserMode = () => useBrowserEngine

// Health Check
export const getHealth = async () => {
  if (useBrowserEngine) return localHealth()
  return api.get('/health')
}

// Upload Document (let browser set multipart boundary automatically)
export const uploadDocument = async (file) => {
  if (useBrowserEngine) return localUploadDocument(file)
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/upload/', formData)
}

// Get Upload Status
export const getUploadStatus = async (docId) => {
  if (useBrowserEngine) {
    const details = await localGetDocumentDetails(docId)
    return { status: 200, data: details.data }
  }
  return api.get(`/upload/status/${docId}`)
}

// Query Knowledge Base
export const queryKnowledge = async (query, topK = 5, filterDocs = null) => {
  if (useBrowserEngine) return localQueryKnowledge(query, topK, filterDocs)
  const payload = { query, top_k: topK }
  if (Array.isArray(filterDocs) && filterDocs.length > 0) {
    payload.filter_docs = filterDocs
  }
  return api.post('/query/', payload)
}

// Search Documents
export const searchDocuments = async (keywords, filterDocs = null) => {
  if (useBrowserEngine) return localSearchDocuments(keywords, filterDocs)
  const payload = { keywords }
  if (Array.isArray(filterDocs) && filterDocs.length > 0) {
    payload.filter_docs = filterDocs
  }
  return api.post('/query/search', payload)
}

// List Documents
export const listDocuments = async () => {
  if (useBrowserEngine) return localListDocuments()
  return api.get('/admin/documents')
}

// Get Document Details
export const getDocumentDetails = async (docId) => {
  if (useBrowserEngine) return localGetDocumentDetails(docId)
  return api.get(`/admin/documents/${docId}`)
}

// Delete Document
export const deleteDocument = async (docId) => {
  if (useBrowserEngine) return localDeleteDocument(docId)
  return api.delete(`/admin/documents/${docId}`)
}

// Get Statistics
export const getStatistics = async () => {
  if (useBrowserEngine) return localGetStatistics()
  return api.get('/admin/stats')
}

// Clear All Data
export const clearAllData = async () => {
  if (useBrowserEngine) return localClearAllData()
  return api.post('/admin/clear')
}

export default api
