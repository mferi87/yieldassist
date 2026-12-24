import axios from 'axios'

const API_URL = import.meta.env.VITE_API_URL ?? ''

let tokenGetter: (() => string | null) | null = null
let unauthorizedHandler: (() => void) | null = null

export function registerAuthHandlers(
    getToken: () => string | null,
    onUnauthorized: () => void
) {
    tokenGetter = getToken
    unauthorizedHandler = onUnauthorized
}

function readTokenFallback(): string | null {
    const storeToken = tokenGetter?.()
    if (storeToken) return storeToken
    try {
        const raw = localStorage.getItem('auth-storage')
        if (!raw) return null
        const parsed = JSON.parse(raw)
        return parsed?.state?.token ?? null
    } catch {
        return null
    }
}

export const api = axios.create({
    baseURL: API_URL,
    headers: {
        'Content-Type': 'application/json',
    },
})

// Attach Authorization header dynamically on every request (avoids hydration race)
api.interceptors.request.use((config) => {
    const token = readTokenFallback()
    if (token && !config.headers?.Authorization) {
        config.headers.Authorization = `Bearer ${token}`
    }
    return config
})

// Add response interceptor to handle 401 errors
api.interceptors.response.use(
    (response) => response,
    (error) => {
        const requestUrl: string = error.config?.url ?? ''
        const isAuthEndpoint =
            requestUrl.includes('/api/auth/login') ||
            requestUrl.includes('/api/auth/register')

        if (error.response?.status === 401 && !isAuthEndpoint) {
            // Clear auth state cleanly on 401
            unauthorizedHandler?.()
            localStorage.removeItem('auth-storage')
            if (window.location.pathname !== '/login') {
                window.location.href = '/login'
            }
        }
        return Promise.reject(error)
    }
)
