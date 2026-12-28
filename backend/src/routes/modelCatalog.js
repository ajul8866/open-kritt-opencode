import { Router } from 'express';

import { prisma } from '../db.js';
import { buildModelCatalogResponse, hasModelCatalog } from '../lib/modelCatalog.js';
import { availableHarnesses, configuredModelProviders } from '../lib/modelProviders.js';

async function findCatalogs(providerIds) {
  if (!providerIds.length) return [];
  return prisma.modelCatalog.findMany({ where: { provider: { in: providerIds } } });
}

export function createModelCatalogRouter({
  getConfiguredProviders = configuredModelProviders,
  getCatalogs = findCatalogs,
  getHarnesses = availableHarnesses,
} = {}) {
  const router = Router();

  // GET /api/model-catalog — configured provider input modes and cached models.
  router.get('/', async (req, res, next) => {
    try {
      const providers = getConfiguredProviders();
      const catalogProviders = providers.filter(hasModelCatalog);
      const catalogs = await getCatalogs(catalogProviders);
      const catalog = buildModelCatalogResponse(providers, catalogs);
      res.json({
        providers: catalog.providers.map((entry) => ({ ...entry, harnesses: getHarnesses(entry.provider) })),
      });
    } catch (e) {
      next(e);
    }
  });

  return router;
}

export default createModelCatalogRouter();
