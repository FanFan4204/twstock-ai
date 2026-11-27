"""年報 PDF 下載與向量資料庫分析（RAG）。

功能與課本的 Ch07 模組等效，實作重寫：
- 所有路徑由 base_dir 決定，不再寫死 Colab 雲端路徑
- langchain 1.x 原生 import（不需要 runtime 修補）
- embeddings 可注入（預設 OpenAIEmbeddings，可換其他相容實作）
- requests 有 timeout、年報下載失敗會重試
"""
import io
import logging
import os
import random
import time
import zipfile

import requests
from bs4 import BeautifulSoup
from langchain_classic.chains.summarize import load_summarize_chain
from langchain_community.document_loaders import PDFPlumberLoader
from langchain_community.vectorstores import FAISS
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from ._utils import default_data_dir
from .analysis import DEFAULT_MODEL


class PdfLoader:
    """年報分析器。

    base_dir 為資料根目錄：PDF 存到 base_dir/PDF/、向量庫存到 base_dir/DB/。
    embeddings 可傳入任何 langchain 相容的 Embeddings 實作；
    未指定時使用 OpenAIEmbeddings（需要 openai_api_key）。
    """

    def __init__(self, openai_api_key, base_dir=None, model=DEFAULT_MODEL,
                 embeddings=None):
        os.environ['OPENAI_API_KEY'] = openai_api_key  # 供 notebook 中直接 new OpenAIEmbeddings() 使用
        self.api_key = openai_api_key
        self.base_dir = base_dir or default_data_dir()
        self.embeddings = embeddings
        self.llm = ChatOpenAI(model=model, api_key=openai_api_key)
        self.data_prompt = ChatPromptTemplate.from_messages(messages=[
            ("system", "你的任務是對年報資訊進行摘要總結。"
                       "以下為提供的年報資訊：{text},"
                       "請給我重點數據, 如銷售增長情形、營收變化、開發項目等,"
                       "最後請使用繁體中文輸出報告")])
        self.data_chain = load_summarize_chain(
            llm=self.llm, chain_type='stuff', prompt=self.data_prompt)

    @property
    def pdf_dir(self):
        return os.path.join(self.base_dir, 'PDF')

    @property
    def db_dir(self):
        return os.path.join(self.base_dir, 'DB')

    def _make_embeddings(self):
        if self.embeddings is not None:
            return self.embeddings
        return OpenAIEmbeddings(chunk_size=100, api_key=self.api_key)

    # 從公開資訊觀測站下載年度年報 PDF
    def annual_report(self, stock_id, year, retries=3):
        url = 'https://doc.twse.com.tw/server-java/t57sb01'
        os.makedirs(self.pdf_dir, exist_ok=True)
        dest = os.path.join(self.pdf_dir, f'{year}_{stock_id}.pdf')

        last_err = None
        for attempt in range(1, retries + 1):
            try:
                self._download_annual_report(url, stock_id, year, dest)
                return dest
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f'{stock_id} 第 {attempt} 次下載失敗：{e}')
                if attempt < retries:
                    time.sleep(10 * attempt)
        raise last_err

    def _download_annual_report(self, url, stock_id, year, dest):
        wait_time = random.uniform(2, 6)
        data = {
            "id": "", "key": "", "step": "1",
            "co_id": stock_id, "year": year, "seamon": "",
            "mtype": 'F', "dtype": 'F04',
        }
        with requests.post(url, data=data, timeout=60) as response:
            response.raise_for_status()
            time.sleep(wait_time)
            link = BeautifulSoup(response.text, 'html.parser')
            anchor = link.find('a')
            if anchor is None:
                raise ValueError('觀測站回應中找不到檔案連結（該公司可能無此年度年報）')
            filename = anchor.text

        data2 = {'step': '9', 'kind': 'F', 'co_id': stock_id, 'filename': filename}

        if filename.split('.')[-1] == 'zip':
            with requests.post(url, data=data2, timeout=120) as response2:
                response2.raise_for_status()
                zip_data = io.BytesIO(response2.content)
                with zipfile.ZipFile(zip_data) as myzip:
                    for file_info in myzip.namelist():
                        if file_info.endswith('.pdf'):
                            with myzip.open(file_info) as myfile:
                                with open(dest, 'wb') as f:
                                    f.write(myfile.read())
                            print('ok')
                            return
                raise ValueError('ZIP 中找不到 PDF')
        else:
            with requests.post(url, data=data2, timeout=60) as response2:
                response2.raise_for_status()
                time.sleep(wait_time)
                link = BeautifulSoup(response2.text, 'html.parser')
                href = link.find('a')['href']

            response3 = requests.get('https://doc.twse.com.tw' + href, timeout=120)
            response3.raise_for_status()
            time.sleep(wait_time)
            with open(dest, 'wb') as f:
                f.write(response3.content)
            print('OK')

    # PDF → 文字塊 → 向量資料庫（存到 db_dir）
    def pdf_loader(self, file, size=600, overlap=60):
        logging.getLogger("pdfminer").setLevel(logging.ERROR)
        loader = PDFPlumberLoader(file)
        doc = loader.load()
        text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=size, chunk_overlap=overlap)
        docs = text_splitter.split_documents(doc)

        embeddings = self._make_embeddings()
        faiss_db = FAISS.from_documents(docs, embeddings)

        # 相容 Windows 與 posix 路徑的檔名解析
        file_name = os.path.splitext(os.path.basename(file))[0]
        os.makedirs(self.db_dir, exist_ok=True)
        faiss_db.save_local(os.path.join(self.db_dir, file_name))
        return faiss_db

    # 從向量資料庫取相關段落並摘要
    def analyze_chain(self, db, query):
        data = db.similarity_search(query, k=5)
        result = self.data_chain.invoke({"input_documents": data})
        return result['output_text']

    # 讀取已存在的向量資料庫
    def load_db(self, name):
        return FAISS.load_local(
            folder_path=os.path.join(self.db_dir, name),
            embeddings=self._make_embeddings(),
            allow_dangerous_deserialization=True)
