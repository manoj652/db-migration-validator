-- Demo SOURCE: SQL Server "CoreBanking" (needs SQL Server 2022+ for GENERATE_SERIES).
-- Batches are separated by GO lines (scripts/seed_demo.py splits on them).
IF DB_ID('CoreBanking') IS NOT NULL BEGIN ALTER DATABASE CoreBanking SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE CoreBanking; END
GO
CREATE DATABASE CoreBanking COLLATE SQL_Latin1_General_CP1_CI_AS
GO
USE CoreBanking
GO
CREATE TABLE dbo.Branches (
    BranchCode char(6)       CONSTRAINT PK_Branches PRIMARY KEY,
    BranchName nvarchar(100) NOT NULL,
    IFSC       char(11)      NOT NULL,
    City       nvarchar(60)  NULL
);
CREATE TABLE dbo.Customers (
    CustomerId   bigint IDENTITY(1,1) CONSTRAINT PK_Customers PRIMARY KEY,
    CIF          varchar(20)   NOT NULL CONSTRAINT UX_Customers_CIF UNIQUE,
    FullName     nvarchar(200) NOT NULL,
    DateOfBirth  date          NULL,
    NationalId   varchar(20)   NULL,
    Email        nvarchar(320) NULL,
    MobileNumber varchar(20)   NULL,
    KycStatus    char(1)       NOT NULL CONSTRAINT DF_Customers_Kyc DEFAULT ('P'),
    CreatedAt    datetime2(7)  NOT NULL CONSTRAINT DF_Customers_Created DEFAULT (sysutcdatetime())
);
CREATE TABLE dbo.Accounts (
    AccountId        bigint IDENTITY(1,1) CONSTRAINT PK_Accounts PRIMARY KEY,
    AccountNumber    varchar(20)   NOT NULL CONSTRAINT UX_Accounts_Number UNIQUE,
    CustomerId       bigint        NOT NULL CONSTRAINT FK_Accounts_Customers REFERENCES dbo.Customers (CustomerId),
    BranchCode       char(6)       NOT NULL CONSTRAINT FK_Accounts_Branches REFERENCES dbo.Branches (BranchCode),
    ProductCode      varchar(10)   NOT NULL,
    CurrencyCode     char(3)       NOT NULL,
    Balance          decimal(19,4) NOT NULL CONSTRAINT DF_Accounts_Balance DEFAULT ((0)),
    AvailableBalance decimal(19,4) NOT NULL CONSTRAINT DF_Accounts_Available DEFAULT ((0)),
    Status           char(1)       NOT NULL CONSTRAINT CK_Accounts_Status CHECK (Status IN ('A', 'D', 'C')),
    OpenedOn         date          NOT NULL
);
CREATE TABLE dbo.Transactions (
    TxnId        bigint IDENTITY(1,1) CONSTRAINT PK_Transactions PRIMARY KEY,
    AccountId    bigint            NOT NULL CONSTRAINT FK_Transactions_Accounts REFERENCES dbo.Accounts (AccountId),
    TxnRef       uniqueidentifier  NOT NULL CONSTRAINT UX_Transactions_Ref UNIQUE,
    TxnType      char(2)           NOT NULL,
    Amount       money             NOT NULL CONSTRAINT CK_Transactions_Amount CHECK (Amount <> 0),
    CurrencyCode char(3)           NOT NULL,
    BookingTs    datetimeoffset(7) NOT NULL,
    ValueDate    date              NOT NULL,
    ChannelCode  varchar(10)       NOT NULL
);
CREATE INDEX IX_Transactions_Account_Booking ON dbo.Transactions (AccountId, BookingTs);
CREATE TABLE dbo.Cards (
    CardId      bigint IDENTITY(1,1) CONSTRAINT PK_Cards PRIMARY KEY,
    AccountId   bigint      NOT NULL CONSTRAINT FK_Cards_Accounts REFERENCES dbo.Accounts (AccountId),
    CardNumber  varchar(19) NOT NULL,
    ExpiryMonth tinyint     NOT NULL,
    ExpiryYear  smallint    NOT NULL,
    CVV2        char(3)     NULL,          -- legacy column nobody dropped
    CardStatus  char(1)     NOT NULL
);
CREATE TABLE dbo.AuditTrail (
    AuditId   bigint IDENTITY(1,1) CONSTRAINT PK_AuditTrail PRIMARY KEY,
    TableName nvarchar(128) NOT NULL,
    RecordId  bigint        NOT NULL,
    Action    char(1)       NOT NULL,
    ChangedAt datetime2(3)  NOT NULL DEFAULT (sysutcdatetime())
);
GO
CREATE VIEW dbo.vw_AccountBalances AS
SELECT CurrencyCode, BranchCode, COUNT(*) AS Accounts, SUM(Balance) AS Balance
FROM dbo.Accounts GROUP BY CurrencyCode, BranchCode
GO
CREATE PROCEDURE dbo.usp_EndOfDay AS
BEGIN SET NOCOUNT ON; UPDATE dbo.Accounts SET AvailableBalance = Balance; END
GO
CREATE TRIGGER dbo.trg_Transactions_Audit ON dbo.Transactions AFTER INSERT AS
BEGIN SET NOCOUNT ON; INSERT dbo.AuditTrail (TableName, RecordId, Action) SELECT N'Transactions', TxnId, 'I' FROM inserted; END
GO
INSERT dbo.Branches VALUES ('BR0001', N'Mumbai Fort', 'BANK0000001', N'Mumbai'),
                           ('BR0002', N'Bengaluru MG Road', 'BANK0000002', N'Bengaluru'),
                           ('BR0003', N'Chennai Anna Salai', 'BANK0000003', N'Chennai');
INSERT dbo.Customers (CIF, FullName, DateOfBirth, NationalId, Email, MobileNumber, CreatedAt)
SELECT CONCAT('CIF', RIGHT(CONCAT('0000000', value), 7)), CONCAT(N'Customer ', value),
       DATEADD(day, -37 * value, '2000-01-01'), CONCAT('ABCDE', RIGHT(CONCAT('0000', value), 4), 'F'),
       CONCAT(N'cust', value, N'@example.in'), CONCAT('+9198', RIGHT(CONCAT('00000000', value), 8)),
       DATEADD(minute, value, '2026-01-01T00:00:00')
FROM GENERATE_SERIES(1, 300) ORDER BY value;
INSERT dbo.Accounts (AccountNumber, CustomerId, BranchCode, ProductCode, CurrencyCode, Balance, AvailableBalance, Status, OpenedOn)
SELECT CONCAT('50100', RIGHT(CONCAT('0000000000', value), 10)), 1 + value % 300, CONCAT('BR000', 1 + value % 3),
       CASE value % 2 WHEN 0 THEN 'SAVINGS' ELSE 'CURRENT' END,
       CASE value % 3 WHEN 0 THEN 'INR' WHEN 1 THEN 'USD' ELSE 'EUR' END,
       CAST(value AS decimal(19,4)) * 1234.5678, CAST(value AS decimal(19,4)) * 1234.5678, 'A',
       DATEADD(day, value, '2020-01-01')
FROM GENERATE_SERIES(1, 600) ORDER BY value;
DISABLE TRIGGER dbo.trg_Transactions_Audit ON dbo.Transactions;
INSERT dbo.Transactions (AccountId, TxnRef, TxnType, Amount, CurrencyCode, BookingTs, ValueDate, ChannelCode)
SELECT 1 + value % 600,
       CAST(CONCAT('00000000-0000-0000-0000-', RIGHT(CONCAT('000000000000', value), 12)) AS uniqueidentifier),
       CASE value % 2 WHEN 0 THEN 'CR' ELSE 'DR' END,
       CAST(value AS money) * 1.2345,
       CASE (1 + value % 600) % 3 WHEN 0 THEN 'INR' WHEN 1 THEN 'USD' ELSE 'EUR' END,
       DATEADD(minute, value, CAST('2026-11-01T09:00:00+05:30' AS datetimeoffset(7))),
       DATEADD(day, value / 1000, CAST('2026-11-01' AS date)),
       CASE value % 3 WHEN 0 THEN 'UPI' WHEN 1 THEN 'NEFT' ELSE 'ATM' END
FROM GENERATE_SERIES(1, 6000) ORDER BY value;
ENABLE TRIGGER dbo.trg_Transactions_Audit ON dbo.Transactions;
INSERT dbo.Cards (AccountId, CardNumber, ExpiryMonth, ExpiryYear, CVV2, CardStatus)
SELECT value, CONCAT('4111110000', RIGHT(CONCAT('000000', value), 6)), 12, 2029,
       RIGHT(CONCAT('000', (value * 7) % 1000), 3), 'A'
FROM GENERATE_SERIES(1, 300) ORDER BY value;
GO
