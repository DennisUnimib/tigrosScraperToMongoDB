#!/usr/bin/env python3
"""
Tigros Product Scraper for GitHub Actions
"""

import os
import sys
import time
import logging
import requests
import re
from datetime import datetime
from typing import List, Dict, Set, Optional
from tqdm import tqdm
import random

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from chromedriver_py import binary_path
from pymongo import MongoClient

# Configurazione logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler('scraper.log')
    ]
)
logger = logging.getLogger(__name__)


def setup_chrome_driver():
    """Configura e restituisce il driver Chrome per GitHub Actions"""
    chrome_options = Options()
    chrome_options.add_argument('--headless')
    chrome_options.add_argument('--no-sandbox')
    chrome_options.add_argument('--disable-dev-shm-usage')
    chrome_options.add_argument('--disable-gpu')
    chrome_options.add_argument('--window-size=1920,1080')
    chrome_options.add_argument('--disable-blink-features=AutomationControlled')
    chrome_options.add_argument("user-agent=Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
    
    service = Service(executable_path=binary_path)
    driver = webdriver.Chrome(service=service, options=chrome_options)
    return driver


def login_to_tigros(driver, email: str, password: str) -> bool:
    """Esegue il login su Tigros.it"""
    try:
        logger.info("Accesso a Tigros.it...")
        driver.get("https://www.tigros.it")
        time.sleep(3)
        
        # Gestione cookie banner
        try:
            cookie_button = WebDriverWait(driver, 5).until(
                EC.element_to_be_clickable((By.CSS_SELECTOR, "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll"))
            )
            cookie_button.click()
            logger.info("Cookie banner accettato")
            time.sleep(2)
        except Exception as e:
            logger.info("Cookie banner non trovato o già accettato")
        
        # Apertura finestra login
        login_button = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, 'button[aria-label="Apri carrello"]'))
        )
        login_button.click()
        logger.info("Finestra login aperta")
        time.sleep(3)
        
        # Compilazione form
        email_input = WebDriverWait(driver, 10).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, "input[type='email']"))
        )
        password_input = driver.find_element(By.CSS_SELECTOR, "input[type='password']")
        
        email_input.clear()
        email_input.send_keys(email)
        
        password_input.clear()
        password_input.send_keys(password)
        
        # Submit
        submit_button = driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
        submit_button.click()
        logger.info("Credenziali inviate, attesa risposta...")
        time.sleep(5)
        
        driver.save_screenshot("after_login.png")
        logger.info("Login completato con successo")
        return True
        
    except Exception as e:
        logger.error(f"Errore durante il login: {e}")
        driver.save_screenshot("login_error.png")
        return False


def get_category_ids() -> List[int]:
    """Recupera tutti gli ID delle categorie dall'API"""
    url = "https://www.tigros.it/ebsn/api/category?filtered=true&depth=4&hash=w0d0t0"
    
    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        category_ids = []
        
        def extract_ids(categories):
            for cat in categories:
                cat_id = cat.get("categoryId")
                if isinstance(cat_id, int) and re.fullmatch(r"\d{4}", str(cat_id)):
                    category_ids.append(cat_id)
                if "categories" in cat and isinstance(cat["categories"], list):
                    extract_ids(cat["categories"])
        
        extract_ids(data.get("data", {}).get("categories", []))
        logger.info(f"Trovate {len(category_ids)} categorie")
        return category_ids
        
    except Exception as e:
        logger.error(f"Errore nel recupero delle categorie: {e}")
        return []


class TigrosProductScraper:
    """Scraper per recuperare prodotti da Tigros"""
    
    def __init__(
        self,
        webdriver,
        mongo_uri: str,
        db_name: str = "tigros",
        collection_name: str = "products",
        delay: float = 2.0,
        max_retries: int = 5,
        backoff_factor: float = 2.0
    ):
        self.base_url = "https://www.tigros.it/ebsn/api/products"
        self.delay = delay
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.webdriver = webdriver
        self.session = requests.Session()
        
        self.session.request = self._add_timeout_to_session(self.session.request)
        
        logger.info("Copia cookie dalla sessione Selenium...")
        self._copy_cookies_from_webdriver()
        
        self.mongo_client = MongoClient(mongo_uri)
        self.db = self.mongo_client[db_name]
        self.collection = self.db[collection_name]
        self.collection.create_index("productId", unique=True)
        
        logger.info(f"Connesso a MongoDB - Database: {db_name}, Collection: {collection_name}")
    
    def _add_timeout_to_session(self, original_request):
        def new_request(*args, **kwargs):
            kwargs.setdefault('timeout', 30)
            return original_request(*args, **kwargs)
        return new_request
    
    def _copy_cookies_from_webdriver(self):
        for cookie in self.webdriver.get_cookies():
            self.session.cookies.set(cookie['name'], cookie['value'])
        
        user_agent = self.webdriver.execute_script("return navigator.userAgent;")
        self.session.headers.update({
            'User-Agent': user_agent,
            'Accept': 'application/json',
            'Accept-Language': 'it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7',
            'Referer': 'https://www.tigros.it/',
            'Connection': 'keep-alive'
        })
    
    def _refresh_session(self):
        logger.info("Aggiornamento cookie dalla sessione Selenium...")
        self.session.cookies.clear()
        self._copy_cookies_from_webdriver()
    
    def _generate_hash(self) -> str:
        now = datetime.now()
        week = now.isocalendar()[1]
        return f"w{week}d{now.strftime('%Y-%m-%d')}t{now.hour * 10 + now.minute // 6}"
    
    def test_session(self) -> bool:
        try:
            params = {
                'parent_category_id': 1113,
                'category_id': '',
                'page': 1,
                'page_size': 1,
                'sort': '',
                'promo': 'false',
                'new_product': 'false',
                'hash': self._generate_hash()
            }
            
            response = self.session.get(self.base_url, params=params, timeout=10)
            response.raise_for_status()
            data = response.json()
            
            products = data.get('data', {}).get('products', [])
            if products and products[0].get('priceDisplay') is not None:
                logger.info("Sessione autenticata correttamente")
                return True
            else:
                logger.warning("Sessione potrebbe non essere autenticata")
                return False
                
        except Exception as e:
            logger.error(f"Errore nel test della sessione: {e}")
            return False
    
    def get_products_page(self, parent_category_id: int, page: int = 1, page_size: int = 24) -> Optional[Dict]:
        params = {
            'parent_category_id': parent_category_id,
            'category_id': '',
            'page': page,
            'page_size': page_size,
            'sort': '',
            'promo': 'false',
            'new_product': 'false',
            'hash': self._generate_hash()
        }
        
        for attempt in range(self.max_retries):
            try:
                if attempt > 0:
                    wait_time = self.delay * (self.backoff_factor ** attempt) + random.uniform(0.5, 2.0)
                    logger.info(f"Tentativo {attempt + 1}/{self.max_retries} - Attesa {wait_time:.1f}s...")
                    time.sleep(wait_time)
                    
                    if attempt == 2:
                        self._refresh_session()
                
                response = self.session.get(self.base_url, params=params, timeout=30)
                response.raise_for_status()
                return response.json()
                
            except Exception as e:
                logger.warning(f"Errore (tentativo {attempt + 1}/{self.max_retries}): {e}")
                
                if attempt == self.max_retries - 1:
                    logger.error(f"Tutti i tentativi falliti per categoria {parent_category_id}, pagina {page}")
                    return None
        
        return None
    
    def get_all_products_for_category(self, parent_category_id: int) -> List[Dict]:
        all_products = []
        page = 1
        
        logger.info(f"Recupero prodotti per categoria {parent_category_id}")
        
        while True:
            data = self.get_products_page(parent_category_id, page)
            
            if not data or 'data' not in data or 'products' not in data['data']:
                break
            
            products = data['data']['products']
            page_info = data['data']['page']
            
            if not products:
                break
            
            all_products.extend(products)
            logger.info(f"  Pagina {page}/{page_info['totPages']}: {len(products)} prodotti")
            
            if page >= page_info['totPages']:
                break
            
            page += 1
            time.sleep(self.delay + random.uniform(0, 1))
        
        logger.info(f"Categoria {parent_category_id} completata: {len(all_products)} prodotti")
        return all_products
    
    def scrape_all_categories(self, category_ids: List[int]) -> Set[int]:
        found_product_ids = set()
        total_products = 0
        
        logger.info(f"Inizio scraping di {len(category_ids)} categorie")
        
        for category_id in tqdm(category_ids, desc="Categorie"):
            products = self.get_all_products_for_category(category_id)
            
            if products:
                saved_count = self.save_products(products)
                total_products += saved_count
                found_product_ids.update(p['productId'] for p in products)
                time.sleep(self.delay + random.uniform(1, 3))
        
        logger.info(f"Scraping completato: {total_products} prodotti processati")
        return found_product_ids
    
    def save_products(self, products: List[Dict]) -> int:
        if not products:
            return 0
        
        saved_count = 0
        inserted_count = 0
        updated_count = 0
        
        for product in products:
            try:
                product['last_updated'] = datetime.now()
                
                result = self.collection.update_one(
                    {'productId': product['productId']},
                    {'$set': product},
                    upsert=True
                )
                
                if result.upserted_id:
                    inserted_count += 1
                else:
                    updated_count += 1
                
                saved_count += 1
                
            except Exception as e:
                logger.error(f"Errore nel salvare il prodotto {product.get('productId', 'unknown')}: {e}")
        
        logger.info(f"Salvati: {saved_count} prodotti (nuovi: {inserted_count}, aggiornati: {updated_count})")
        return saved_count
    
    def remove_deleted_products(self, current_product_ids: Set[int]) -> int:
        db_product_ids = set(doc['productId'] for doc in self.collection.find({}, {'productId': 1}))
        products_to_delete = db_product_ids - current_product_ids
        
        if products_to_delete:
            logger.info(f"Rimozione di {len(products_to_delete)} prodotti obsoleti")
            result = self.collection.delete_many({'productId': {'$in': list(products_to_delete)}})
            logger.info(f"Eliminati: {result.deleted_count} prodotti")
            return result.deleted_count
        else:
            logger.info("Nessun prodotto da eliminare")
            return 0
    
    def run(self, category_ids: List[int]):
        start_time = time.time()
        
        try:
            if not self.test_session():
                logger.error("ERRORE: La sessione non è autenticata correttamente!")
                return
            
            current_product_ids = self.scrape_all_categories(category_ids)
            self.remove_deleted_products(current_product_ids)
            
            total_products = self.collection.count_documents({})
            elapsed_time = time.time() - start_time
            
            logger.info("=" * 60)
            logger.info("SCRAPING COMPLETATO")
            logger.info("=" * 60)
            logger.info(f"Prodotti totali nel database: {total_products}")
            logger.info(f"Tempo impiegato: {elapsed_time:.2f} secondi ({elapsed_time/60:.2f} minuti)")
            logger.info("=" * 60)
            
        except Exception as e:
            logger.error(f"Errore durante lo scraping: {e}", exc_info=True)
            raise
        finally:
            self.close()
    
    def close(self):
        self.mongo_client.close()
        logger.info("Connessione MongoDB chiusa")


def main():
    """Funzione principale"""
    # Ottieni credenziali da variabili d'ambiente
    email = os.getenv('TIGROS_EMAIL')
    password = os.getenv('TIGROS_PASSWORD')
    mongo_uri = os.getenv('MONGODB_URI')
    
    if not all([email, password, mongo_uri]):
        logger.error("ERRORE: Mancano le credenziali nelle variabili d'ambiente!")
        logger.error("Richieste: TIGROS_EMAIL, TIGROS_PASSWORD, MONGODB_URI")
        sys.exit(1)
    
    driver = None
    
    try:
        # Setup driver
        driver = setup_chrome_driver()
        
        # Login
        if not login_to_tigros(driver, email, password):
            logger.error("Login fallito!")
            sys.exit(1)
        
        # Ottieni categorie
        category_ids = get_category_ids()
        if not category_ids:
            logger.error("Nessuna categoria trovata!")
            sys.exit(1)
        
        # Avvia scraping
        scraper = TigrosProductScraper(
            webdriver=driver,
            mongo_uri=mongo_uri,
            db_name="tigros",
            collection_name="products",
            delay=2.0,
            max_retries=5,
            backoff_factor=2.0
        )
        
        scraper.run(category_ids)
        
        logger.info("Processo completato con successo!")
        
    except Exception as e:
        logger.error(f"Errore fatale: {e}", exc_info=True)
        sys.exit(1)
        
    finally:
        if driver:
            driver.quit()
            logger.info("Driver chiuso")


if __name__ == "__main__":
    main()
