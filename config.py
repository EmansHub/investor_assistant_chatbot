

import os
import random
import psycopg2
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

# ---------- Setup: environment, investor, database connection, model ----------
load_dotenv()

current_investorID = random.randint(1, 20)

# DB connection 
def get_connection():
    # 1. Save the connection to a variable first
    connection = psycopg2.connect(
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        host=os.getenv("DB_HOST"),
        port=os.getenv("DB_PORT"),
    )

    connection.autocommit = True 

    # 2. Set the RLS variable (using 'app.' to match your policy)
    cursor = connection.cursor()
    cursor.execute("SELECT set_config('app.current_investorID', %s, false);", (str(current_investorID),))
    cursor.close()
    
    # 3. Now return the connection
    return connection


llm = ChatOpenAI(
    model="gpt-5.6-luna",
    reasoning_effort="none",
    temperature=0.0,
    )