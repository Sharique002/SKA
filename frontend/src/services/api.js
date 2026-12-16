import axios from 'axios'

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

console.log('[API] Base URL:', API_BASE_URL)

const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 120000,
})

// Upload Document (let browser set multipart boundary automatically)
export const uploadDocument = async (file) => {
  const formData = new FormData()
  formData.append('file', file)
  return api.post('/upload/', formData)
}

// Get Upload Status
export const getUploadStatus = async (docId) => {
  return api.get(`/upload/status/${docId}`)
}

// Query Knowledge Base
export const queryKnowledge = async (query, topK = 5, filterDocs = null) => {
  const payload = { query, top_k: topK }
  if (Array.isArray(filterDocs) && filterDocs.length > 0) {
    payload.filter_docs = filterDocs
  }
  return api.post('/query/', payload)
}

// Search Documents
export const searchDocuments = async (keywords, filterDocs = null) => {
  const payload = { keywords }
  if (Array.isArray(filterDocs) && filterDocs.length > 0) {
    payload.filter_docs = filterDocs
  }
  return api.post('/query/search', payload)
}

// List Documents
export const listDocuments = async () => {
  return api.get('/admin/documents')
}

// Get Document Details
export const getDocumentDetails = async (docId) => {
  return api.get(`/admin/documents/${docId}`)
}

// Delete Document
export const deleteDocument = async (docId) => {
  return api.delete(`/admin/documents/${docId}`)
}

// Get Statistics
export const getStatistics = async () => {
  return api.get('/admin/stats')
}

// Clear All Data
export const clearAllData = async () => {
  return api.post('/admin/clear')
}

export default api
