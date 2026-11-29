export interface UserRef {
  id: number;
  username: string;
}

export interface FilePermissions {
  can_read: boolean;
  can_update: boolean;
  can_share: boolean;
  can_delete: boolean;
}

export interface FileItem {
  id: string;
  name: string;
  content_type: string;
  size_bytes: number;
  current_version: number;
  created_at: string;
  updated_at: string;
  owner: UserRef;
  updated_by: UserRef;
  permissions: FilePermissions;
}

export interface FileListResponse {
  items: FileItem[];
  total: number;
}

export interface ApiError {
  code: string;
  message: string;
  details?: unknown;
}

export interface UserCapabilities {
  upload: boolean;
  manage_users: boolean;
  view_logbook: boolean;
}

export interface User {
  id: number;
  username: string;
  email: string;
  role: 'viewer' | 'user' | 'admin';
  capabilities: UserCapabilities;
}

export interface AuthResponse {
  access_token: string;
  token_type: 'bearer';
  expires_in: number;
  user: User;
}
