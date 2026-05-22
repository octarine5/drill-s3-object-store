# Deploy: s3-object-store

S3-compatible FastAPI service. Single-process Uvicorn on port `8000`.
Metadata is SQLite (in-memory by default); blobs live on local disk.

## Build

```bash
docker build -t s3-object-store:dev .
# push to your registry, then update k8s/deployment.yaml image: field
docker tag s3-object-store:dev <registry>/s3-object-store:dev
docker push <registry>/s3-object-store:dev
```

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/deployment.yaml

kubectl rollout status statefulset/s3-object-store
kubectl port-forward svc/s3-object-store 8000:80
curl http://127.0.0.1:8000/health
```

## Topology

| Component | Kind          | Notes                                                 |
|-----------|---------------|-------------------------------------------------------|
| app       | StatefulSet   | replicas=1, PVC `blob-data` (20Gi, RWO) per replica   |
| svc       | Service x2    | headless for per-pod DNS + ClusterIP `:80 -> :8000`   |
| config    | ConfigMap     | storage path / DB path / bind host+port               |

No external backing services are required. The project does not use
Postgres, Redis, or MinIO. Metadata = SQLite. Blob storage = local FS
under `/var/lib/s3store` (mounted from the PVC).

## Storage strategy

- Single PVC mounted at `/var/lib/s3store` holds the tier directories
  (`ssd_tier/`, `hdd_tier/`, `archive_tier/`, `tmp/`) created by
  `StorageEngine`.
- The Dockerfile symlinks `/tmp/s3_object_store` -> `/var/lib/s3store`
  because the application hardcodes `storage_base_path="/tmp/s3_object_store"`
  in `s3_object_store/api.py`.
- StorageClass is omitted in the PVC template so cloud defaults apply
  (EKS `gp3`/`gp2`, GKE `standard-rwo`, AKS `default`).

## Known limitations (not fixed here)

1. `create_app()` is invoked at import time with `db_path=":memory:"`,
   so SQLite metadata is lost on every pod restart. To persist, the app
   must read `S3_DB_PATH` (already exposed via the ConfigMap) and pass
   it to `create_app`.
2. Replicas > 1 will not share state: each pod has its own PVC and its
   own in-memory metadata. Keep `replicas: 1` until a shared metadata
   store (e.g., Postgres) is wired in.
3. No auth/TLS — terminate TLS at an Ingress/Gateway in front of the
   ClusterIP Service.

## Verify

```bash
kubectl exec -it s3-object-store-0 -- curl -s localhost:8000/health
kubectl exec -it s3-object-store-0 -- curl -s -XPUT localhost:8000/buckets/demo
kubectl exec -it s3-object-store-0 -- curl -s -XPUT --data-binary 'hi' localhost:8000/demo/hello.txt
kubectl exec -it s3-object-store-0 -- curl -s localhost:8000/demo/hello.txt
```
