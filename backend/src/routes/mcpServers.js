import { Router } from 'express';

import { createMcpServerStore } from '../lib/mcpServers.js';

export function createMcpServersRouter({ store = createMcpServerStore() } = {}) {
  const router = Router();

  router.use((req, res, next) => {
    res.set('Cache-Control', 'no-store');
    next();
  });

  // GET /api/mcp-servers
  router.get('/', async (req, res, next) => {
    try {
      res.json(await store.list());
    } catch (error) {
      next(error);
    }
  });

  // GET /api/mcp-servers/:id
  router.get('/:id', async (req, res, next) => {
    try {
      const server = await store.get(req.params.id);
      if (!server) return res.status(404).json({ error: 'MCP server not found.' });
      res.json(server);
    } catch (error) {
      next(error);
    }
  });

  // POST /api/mcp-servers
  router.post('/', async (req, res, next) => {
    try {
      res.status(201).json(await store.create(req.body));
    } catch (error) {
      next(error);
    }
  });

  // PUT /api/mcp-servers/:id — a blank secret keeps the stored value.
  router.put('/:id', async (req, res, next) => {
    try {
      const server = await store.update(req.params.id, req.body);
      if (!server) return res.status(404).json({ error: 'MCP server not found.' });
      res.json(server);
    } catch (error) {
      next(error);
    }
  });

  // PATCH /api/mcp-servers/:id — turn a server on or off.
  router.patch('/:id', async (req, res, next) => {
    try {
      const server = await store.setEnabled(req.params.id, req.body?.enabled);
      if (!server) return res.status(404).json({ error: 'MCP server not found.' });
      res.json(server);
    } catch (error) {
      next(error);
    }
  });

  // DELETE /api/mcp-servers/:id
  router.delete('/:id', async (req, res, next) => {
    try {
      if (!(await store.remove(req.params.id))) return res.status(404).json({ error: 'MCP server not found.' });
      res.status(204).end();
    } catch (error) {
      next(error);
    }
  });

  return router;
}

export default createMcpServersRouter();
