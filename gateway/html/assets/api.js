/* Typed client for the public REST API reached through nginx. */
const BASE = "/api/v1";

export class ApiError extends Error {
  constructor(status, payload) {
    const error = payload && payload.error ? payload.error : {};
    super(error.message || `Request failed with status ${status}.`);
    this.name = "ApiError";
    this.status = status;
    this.code = error.code || "error";
    this.details = error.details || {};
  }
}

function queryString(query) {
  if (!query) return "";
  const params = new URLSearchParams();
  Object.entries(query).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      params.set(key, String(value));
    }
  });
  const text = params.toString();
  return text ? `?${text}` : "";
}

async function request(method, path, { body, query } = {}) {
  const options = { method, headers: { Accept: "application/json" } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(BASE + path + queryString(query), options);
  } catch (cause) {
    throw new ApiError(0, {
      error: {
        code: "network_error",
        message: "Cannot reach the gateway. Are the containers running?",
        details: {},
      },
    });
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch (cause) {
      payload = null;
    }
  }
  if (!response.ok) throw new ApiError(response.status, payload);
  return payload;
}

export const api = {
  health() {
    return request("GET", "/health");
  },

  equipment: {
    list(query) {
      return request("GET", "/equipment", { query });
    },
    get(id) {
      return request("GET", `/equipment/${encodeURIComponent(id)}`);
    },
    create(data) {
      return request("POST", "/equipment", { body: data });
    },
    update(id, data) {
      return request("PATCH", `/equipment/${encodeURIComponent(id)}`, { body: data });
    },
    remove(id) {
      return request("DELETE", `/equipment/${encodeURIComponent(id)}`);
    },
  },

  loans: {
    list(query) {
      return request("GET", "/loans", { query });
    },
    get(id) {
      return request("GET", `/loans/${encodeURIComponent(id)}`);
    },
    create(data) {
      return request("POST", "/loans", { body: data });
    },
    update(id, data) {
      return request("PATCH", `/loans/${encodeURIComponent(id)}`, { body: data });
    },
    cancel(id) {
      return request("POST", `/loans/${encodeURIComponent(id)}/cancel`);
    },
  },
};
