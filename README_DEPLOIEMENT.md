# WANZAR ASSISTANT v4.1 — déploiement

## Contenu
- `index.html` (+ 2 images) : application complète, à déployer sur Vercel (site statique, HTTPS).
- `backend/` : serveur de relais temps réel (FastAPI + WebSocket) à déployer sur Render.
- `tests/test_ws.py` : tests automatiques du serveur.
- `sw.js`, `manifest.webmanifest`, `icon.svg` : PWA (tablettes hors-ligne, cache de la coquille).

## Ajouts récents
- Console : vol de points animé, joker ×2 par équipe, mise ×1/×2/×3 (risk-it), +15 s de chrono, entracte avec compte à rebours sur l'écran public.
- Script animateur intégré, mode répétition (n'envoie rien aux écrans/tablettes), sous-titres bilingues AR/FR, palmarès et diplômes imprimables (PDF).
- Vote du public : bouton « Vote du public » dans la console ; le public vote via le QR affiché à l'écran. Routes publiques `/api/public/poll` (ouverture réservée à l'animateur de la salle via sa clé) et `/api/public/vote` ; aucune donnée personnelle, votes en mémoire.

## Ce qui change par rapport à la v4.0
1. L'animateur est authentifié : sa console génère une clé secrète (`wanzar2_host_key`, stockée dans son navigateur). Le premier animateur qui se connecte à une salle la réserve ; toute autre clé est refusée.
2. Chaque tablette est vérifiée par le serveur avec son jeton. Les jetons ne sont jamais rediffusés aux écrans ou aux tablettes.
3. Anti-triche du buzzer : temps de réaction plausible (minimum 100 ms), borné par le temps réellement écoulé côté serveur, un seul appui par équipe et par ouverture, identité d'équipe issue du jeton. Un appui douteux est marqué `suspect`.
4. L'API REST `/api/*` exige l'en-tête `X-Admin-Key` (variable `ADMIN_KEY`) ; sans cette variable elle est désactivée. CORS limité à `ALLOWED_ORIGINS`.
5. Version affichée corrigée (v4.1) ; archive nettoyée (plus de `.env.local`, de `__pycache__` ni de copies de l'application).

## Déploiement
Serveur : créer le service Render depuis `backend/render.yaml`. Vérifier `https://<service>.onrender.com/health`.
Application : déployer ce dossier sur Vercel. Si l'adresse du serveur change, ouvrir l'application avec `?ws=wss://<service>.onrender.com`.

## Mode hors-ligne (sans Internet, Wi-Fi local)
Le serveur relais sert aussi l'application : une seule commande suffit sur le PC animateur.
1. `cd backend && python main.py` (ou `..\.venv\Scripts\python.exe main.py`).
2. Ouvrir `http://<IP-locale-du-PC>:8000/` sur la console ; le relais WebSocket utilise automatiquement `ws://<IP-locale-du-PC>:8000`.
3. Distribuer aux tablettes les liens générés dans la console, et ouvrir l'écran public depuis la console — tout passe par le Wi-Fi local, sans Render ni Internet.
4. Autoriser le port 8000 dans le pare-feu. Si l'application est servie séparément (par exemple sur le port 8080), ouvrir la console avec `?ws=ws://<IP-locale-du-PC>:8000` et définir `ALLOWED_ORIGINS=http://<IP-locale-du-PC>:8080` ; les liens générés conservent alors `?ws=`.
5. Sans aucun réseau, le bouton « 🧪 Mode démo » de la console simule les buzzers sur un seul poste.

Restent dépendants d'Internet : polices Google, QR du vote, PeerJS, Gemini et Jitsi. Les questions, images intégrées, buzzer, chrono, scores, palmarès et sauvegarde locale fonctionnent hors-ligne.

## Tests
`cd backend && pip install -r requirements.txt pytest httpx websockets && ADMIN_KEY=secret pytest ../tests -q`

## Limites connues
- Le temps de réaction reste mesuré par la tablette : un appareil modifié peut tricher légèrement (au-dessus de 100 ms). Les tablettes doivent rester sous contrôle des organisateurs.
- L'état de sécurité des salles est en mémoire : après un redémarrage du serveur, l'animateur se reconnecte et republie l'état ; les tablettes réessaient automatiquement.
- Plan Render gratuit : démarrage à froid. La console animateur n'a pas de mot de passe supplémentaire : ne pas diffuser son adresse.
